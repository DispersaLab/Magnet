-- wrk2 Lua script: three-phase benchmark
--   Phase 1: read_user/home_timeline → {"post_ids":[...]}  (least-loaded routing)
--   Phase 2: get_post for each post_id                     (affinity routing by post_id)
--   Phase 3: get_media for each media ref in each post     (affinity routing by media_id)
--
-- Usage: wrk2 -t4 -c50 -R500 -d60s -s bench/read_timeline_zipf.lua http://localhost:8085
--
-- Environment variables:
--   NUM_USERS       number of distinct user IDs to sample from (default 962)
--   TIMELINE_SIZE   number of posts to fetch per request         (default 10)
--   ZIPF_S          Zipf skew parameter                          (default 0.9)
--   SCHEDULER_ADDR  host:port of the Magnet scheduler            (default 127.0.0.1:8085)

local num_users = tonumber(os.getenv("NUM_USERS")    or "962")
local tsz       = tonumber(os.getenv("TIMELINE_SIZE") or "10")
local s         = tonumber(os.getenv("ZIPF_S")        or "0.9")
local scheduler = os.getenv("SCHEDULER_ADDR")         or "127.0.0.1:8085"

-- Precompute Zipf normalisation constant H_{n,s}
local H = 0.0
for i = 1, num_users do H = H + 1.0 / (i ^ s) end

local function zipf()
  local r   = math.random()
  local cum = 0.0
  for i = 1, num_users do
    cum = cum + 1.0 / (i ^ s) / H
    if r <= cum then return i end
  end
  return num_users
end

-- pending: post_ids from timeline responses waiting for get_post
-- media_pending: JSON-ready get_media request bodies
local pending       = {}
local media_pending = {}

local hdrs = {
  ["Content-Type"] = "application/json",
}

function request()
  local body

  if #media_pending > 0 then
    -- Drain one get_media request (affinity-routed by media_id)
    body = table.remove(media_pending, 1)
  elseif #pending > 0 then
    -- Drain one post_id → get_post (affinity-routed by post_id)
    local pid = table.remove(pending, 1)
    body = string.format('{"type":"get_post","post_id":%s}', pid)
  else
    -- Queue empty → fetch a new timeline (least-loaded routing)
    local uid  = zipf()
    local kind = (math.random() < 0.5) and "read_user_timeline" or "read_home_timeline"
    body = string.format(
      '{"type":"%s","user_id":%d,"start":0,"stop":%d}',
      kind, uid, tsz)
  end

  hdrs["Content-Length"] = tostring(#body)
  return wrk.format("POST", "/request", hdrs, body)
end

function response(status, headers, body)
  if status ~= 200 then return end

  -- Timeline response: {"post_ids":[...]}
  local arr = body:match('"post_ids"%s*:%s*%[(.-)%]')
  if arr then
    for pid in arr:gmatch('%d+') do
      table.insert(pending, pid)
    end
    return
  end

  -- get_post response: {"post_id":N,"post_json":"...","media_refs":[...]}
  local pid      = body:match('"post_id"%s*:%s*(%d+)')
  local refs_str = body:match('"media_refs"%s*:%s*%[(.-)%]')
  if pid and refs_str then
    for mid, mtype in refs_str:gmatch('"media_id"%s*:%s*(%d+)%s*,%s*"media_type"%s*:%s*"([^"]+)"') do
      table.insert(media_pending, string.format(
        '{"type":"get_media","post_id":%s,"media_id":%s,"media_type":"%s"}',
        pid, mid, mtype))
    end
  end
end

function done(summary, latency, requests)
  local csv_out    = os.getenv("CSV_OUT")          or ""
  local experiment = os.getenv("EXPERIMENT_NAME")   or "unknown"
  local trate      = os.getenv("TARGET_RATE")       or "?"
  local dur_s      = os.getenv("DURATION_S")        or "?"
  local nusers     = os.getenv("NUM_USERS")          or "962"
  local zipf_s_val = os.getenv("ZIPF_S")             or "0.9"
  local cache_cap  = os.getenv("CACHE_CAPACITY")     or ""

  local function ms(v) return string.format("%.3f", v / 1000.0) end
  local rps = string.format("%.2f", summary.requests / (summary.duration / 1e6))
  local ts  = os.date("%Y-%m-%dT%H:%M:%S")

  local hits, misses, ctotal, ratio, req_ok, req_failed = "","","","","",""
  local imbalance, backends_str = "", ""
  local plugin_score_us, plugin_score_n = "", ""
  local plugin_event_us, plugin_event_n = "", ""
  local ttfb_avg_us, service_time_avg_us = "", ""
  local handle = io.popen("curl -sf http://" .. scheduler .. "/metrics 2>/dev/null")
  if handle then
    local m = handle:read("*a"); handle:close()
    hits             = m:match('"cache_hits":(%d+)')               or ""
    misses           = m:match('"cache_misses":(%d+)')             or ""
    ctotal           = m:match('"cache_total":(%d+)')              or ""
    ratio            = m:match('"cache_hit_ratio_pct":([%d%.]+)')  or ""
    req_ok           = m:match('"requests_ok":(%d+)')              or ""
    req_failed       = m:match('"requests_failed":(%d+)')          or ""
    imbalance        = m:match('"load_imbalance_ratio":([%d%.]+)') or ""
    backends_str     = m:match('"per_backend_requests"%s*:%s*%[(.-)%]') or ""
    plugin_score_us  = m:match('"plugin_score_avg_us":([%d%.]+)')  or ""
    plugin_score_n   = m:match('"plugin_score_count":(%d+)')       or ""
    plugin_event_us  = m:match('"plugin_event_avg_us":([%d%.]+)')  or ""
    plugin_event_n   = m:match('"plugin_event_count":(%d+)')       or ""
    ttfb_avg_us      = m:match('"ttfb_avg_us":([%d%.]+)')          or ""
    service_time_avg_us    = m:match('"service_time_avg_us":([%d%.]+)')        or ""
  end

  local sep = string.rep("─", 50)
  local function us_to_ms(v)
    local n = tonumber(v)
    if not n then return v end
    return string.format("%.3f ms", n / 1000.0)
  end

  io.write("\n" .. sep .. "\n")
  io.write(string.format("  Experiment  : %s\n", experiment))
  io.write(string.format("  Target rate : %s rps   Duration: %s s\n", trate, dur_s))
  io.write(sep .. "\n")

  io.write("  Throughput\n")
  io.write(string.format("    Requests sent  : %d\n", summary.requests))
  io.write(string.format("    Actual RPS     : %s req/s\n", rps))
  if req_failed ~= "" and req_failed ~= "0" then
    io.write(string.format("    Failed         : %s\n", req_failed))
  end

  io.write("  Latency (wrk2 — coordinated omission corrected)\n")
  io.write(string.format("    mean / p50     : %s / %s ms\n",
    string.format("%.3f", latency.mean / 1000.0),
    ms(latency:percentile(50))))
  io.write(string.format("    p75 / p90      : %s / %s ms\n",
    ms(latency:percentile(75)), ms(latency:percentile(90))))
  io.write(string.format("    p99 / p99.9    : %s / %s ms\n",
    ms(latency:percentile(99)), ms(latency:percentile(99.9))))
  io.write(string.format("    max            : %s ms\n", ms(latency.max)))

  if ratio ~= "" then
    io.write("  Cache\n")
    io.write(string.format("    Hit ratio      : %s%%  (%s hits / %s total, %s misses)\n",
      string.format("%.2f", tonumber(ratio) or 0), hits, ctotal, misses))
  end

  if imbalance ~= "" then
    io.write("  Load distribution\n")
    io.write(string.format("    Imbalance      : %s  (per backend: [%s])\n",
      string.format("%.4f", tonumber(imbalance) or 0), backends_str))
  end

  io.write("  Scheduler latency\n")
  if ttfb_avg_us ~= "" then
    io.write(string.format("    TTFB avg       : %s  (%s calls)\n",
      us_to_ms(ttfb_avg_us), req_ok ~= "" and req_ok or "?"))
  end
  if service_time_avg_us ~= "" then
    io.write(string.format("    Stream avg     : %s  (%s calls)\n",
      us_to_ms(service_time_avg_us), req_ok ~= "" and req_ok or "?"))
  end
  if plugin_score_us ~= "" then
    io.write(string.format("    Plugin score   : %s µs avg  (%s calls)\n",
      string.format("%.2f", tonumber(plugin_score_us) or 0), plugin_score_n))
  end
  if plugin_event_us ~= "" then
    io.write(string.format("    Plugin event   : %s µs avg  (%s calls)\n",
      string.format("%.2f", tonumber(plugin_event_us) or 0), plugin_event_n))
  end
  io.write(sep .. "\n\n")

  if csv_out ~= "" then
    local f = io.open(csv_out, "r")
    local needs_header = (f == nil)
    if f then f:close() end
    local out = io.open(csv_out, "a")
    if out then
      if needs_header then
        out:write(
          "timestamp,experiment,target_rate,duration_s,users,zipf_s,cache_capacity," ..
          "requests_sent,rps,latency_mean_ms,latency_p50_ms,latency_p75_ms," ..
          "latency_p90_ms,latency_p99_ms,latency_p999_ms,latency_max_ms," ..
          "cache_hits,cache_misses,cache_total,cache_hit_ratio_pct,req_ok,req_failed," ..
          "load_imbalance_ratio,plugin_score_avg_us,plugin_score_count," ..
          "plugin_event_avg_us,plugin_event_count,ttfb_avg_us,service_time_avg_us\n")
      end
      out:write(string.format(
        "%s,%s,%s,%s,%s,%s,%s,%d,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s\n",
        ts, experiment, trate, dur_s, nusers, zipf_s_val, cache_cap,
        summary.requests, rps,
        ms(latency.mean), ms(latency:percentile(50)), ms(latency:percentile(75)),
        ms(latency:percentile(90)), ms(latency:percentile(99)), ms(latency:percentile(99.9)),
        ms(latency.max),
        hits, misses, ctotal, ratio, req_ok, req_failed, imbalance,
        plugin_score_us, plugin_score_n, plugin_event_us, plugin_event_n,
        ttfb_avg_us, service_time_avg_us))
      out:close()
      io.write(string.format("Results appended : %s\n", csv_out))
    end
  end
end
