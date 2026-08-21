"""
Custom social graph initializer for DeathStarBench social network.

Extends the upstream init_social_graph.py with configurable post and media
parameters so that experiments are reproducible and cover a range of payload
sizes.

Usage:
    python3 init_social_graph.py [options]

Parameters (all have defaults; override via CLI flags):
    --seed              INT   PRNG seed for reproducibility            (default: 42)
    --graph             STR   graph name in datasets/social-graph/     (default: socfb-Reed98)
    --ip                STR   NGINX host                               (default: 127.0.0.1)
    --port              INT   NGINX port                               (default: 8080)
    --media-url         STR   media-frontend base URL                  (default: http://127.0.0.1:8081)
    --rate              FLT   arrival rate for register/follow/compose  (default: 1000)
    --media-rate        FLT   arrival rate for image uploads (img/s)   (default: 10)
    --limit             INT   max simultaneous HTTP connections         (default: 200)
    --compose                 compose initial posts (default: off)
    --posts-min         INT   min posts per user                       (default: 20)
    --posts-max         INT   max posts per user                       (default: 20)
    --text-len-min      INT   min post text length in chars            (default: 64)
    --text-len-max      INT   max post text length in chars            (default: 1024)
    --mentions-max      INT   max @mentions per post                   (default: 3)
    --urls-max          INT   max URLs per post                        (default: 2)
    --media-count-min   INT   min image attachments per post           (default: 1)
    --media-max         INT   max image attachments per post           (default: 5)

Compose flow (two phases):
    Phase 1 — Image uploads (rate-limited at --media-rate):
        For each planned image, upload raw bytes to media-frontend
        (POST /upload-media).  nginx assigns a media_id from its
        request_id; the response JSON carries {"media_id": "...",
        "media_type": "..."}.  Failed uploads are skipped silently.

    Phase 2 — Post composition (rate-limited at --rate):
        Compose each post using the nginx-assigned media_ids from
        phase 1 (POST /wrk2-api/post/compose).

    Using separate rates lets you keep --media-rate low enough that
    media-mongodb is not overwhelmed, while --rate can stay high for
    the social-graph operations.

Image size:
    Sampled from a normal distribution N(mu=1MB, sigma=2MB) clamped
    to [1KB, 8MB].  Sizes are determined deterministically from --seed
    during planning; actual bytes are generated with os.urandom just
    before each upload (content is irrelevant for the experiment).
"""

import aiohttp
import asyncio
import os
import random
import string
import argparse

_MEDIA_SIZE_MU    = 1_048_576      # 1 MB
_MEDIA_SIZE_SIGMA = 2 * 1_048_576  # 2 MB
_MEDIA_SIZE_MIN   = 1_024          # 1 KB  (clamp lower bound)
_MEDIA_SIZE_MAX   = 8 * 1_048_576  # 8 MB  (clamp upper bound)


def _sample_media_size_bytes(rng: random.Random) -> int:
    size = int(rng.gauss(_MEDIA_SIZE_MU, _MEDIA_SIZE_SIGMA))
    return max(_MEDIA_SIZE_MIN, min(size, _MEDIA_SIZE_MAX))

def rand_str(n: int, rng: random.Random) -> str:
    chars = string.ascii_letters + string.digits
    return ''.join(rng.choices(chars, k=n))


def _make_text(user_id, num_users, rng, cfg):
    text = rand_str(rng.randint(cfg.text_len_min, cfg.text_len_max), rng)
    for _ in range(rng.randint(0, cfg.mentions_max)):
        mid = user_id
        while mid == user_id:
            mid = rng.randint(0, num_users - 1)
        text += ' @username_' + str(mid)
    for _ in range(rng.randint(0, cfg.urls_max)):
        text += ' http://' + rand_str(32, rng)
    return text

async def upload_register(session, addr, user):
    payload = {
        'first_name': 'first_name_' + user,
        'last_name':  'last_name_'  + user,
        'username':   'username_'   + user,
        'password':   'password_'   + user,
        'user_id':    user,
    }
    async with session.post(addr + '/wrk2-api/user/register', data=payload) as resp:
        return await resp.text()


async def upload_follow(session, addr, user_0, user_1):
    payload = {
        'user_name':     'username_' + user_0,
        'followee_name': 'username_' + user_1,
    }
    async with session.post(addr + '/wrk2-api/user/follow', data=payload) as resp:
        return await resp.text()


async def upload_media(session, media_url, size, media_type="png"):
    try:
        img_bytes = os.urandom(size)
        form = aiohttp.FormData()
        form.add_field(
            "file", img_bytes,
            content_type="application/octet-stream",
            filename=f"img.{media_type}",
        )
        async with session.post(f"{media_url}/upload-media", data=form) as resp:
            if not resp.ok:
                return None, None
            j = await resp.json(content_type=None)
            return j.get("media_id"), j.get("media_type", media_type)
    except Exception:
        return None, None


async def _post_compose(session, addr, user_id, text, media):
    media_ids   = ','.join(f'"{m[0]}"' for m in media)
    media_types = ','.join(f'"{m[1]}"' for m in media)
    payload = {
        'username':    'username_' + str(user_id),
        'user_id':     str(user_id),
        'text':        text,
        'media_ids':   f'[{media_ids}]',
        'media_types': f'[{media_types}]',
        'post_type':   '0',
    }
    async with session.post(addr + '/wrk2-api/post/compose', data=payload) as resp:
        return await resp.text()

def print_results(results):
    ok = 0
    err_counts: dict[str, int] = {}
    for r in results:
        if isinstance(r, BaseException):
            key = type(r).__name__
            err_counts[key] = err_counts.get(key, 0) + 1
        elif r == '' or (isinstance(r, str) and r.startswith('Success')):
            ok += 1
        else:
            key = r[:80].strip() if isinstance(r, str) else repr(r)[:80]
            err_counts[key] = err_counts.get(key, 0) + 1
    if ok:
        print(f'  Succeeded: {ok}')
    for msg, n in err_counts.items():
        print(f'  Failed: {n}  {msg}')


async def _run_at_rate(coros, rate, semaphore, label, log_every=200,
                       return_exceptions=False):
    interval = 1.0 / rate
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    pending = []
    count = 0

    async def _run(coro):
        async with semaphore:
            return await coro

    for coro in coros:
        pending.append(asyncio.ensure_future(_run(coro)))
        count += 1
        if count % log_every == 0:
            print(f'  {label}: {count}')
        deadline = t0 + count * interval
        delay = deadline - loop.time()
        if delay > 0:
            await asyncio.sleep(delay)

    return await asyncio.gather(*pending, return_exceptions=return_exceptions)


async def register(addr, nodes, rate, limit):
    sem = asyncio.Semaphore(limit)
    conn = aiohttp.TCPConnector(limit=limit)
    async with aiohttp.ClientSession(connector=conn) as session:
        print('[init] Registering users...')
        coros = (upload_register(session, addr, str(i)) for i in range(nodes))
        results = await _run_at_rate(coros, rate, sem, 'registered')
    print_results(results)


async def follow(addr, edges, rate, limit):
    sem = asyncio.Semaphore(limit)
    conn = aiohttp.TCPConnector(limit=limit)
    async with aiohttp.ClientSession(connector=conn) as session:
        print('[init] Adding follows...')
        def _follow_coros():
            for e in edges:
                yield upload_follow(session, addr, e[0], e[1])
                yield upload_follow(session, addr, e[1], e[0])
        results = await _run_at_rate(_follow_coros(), rate, sem, 'follows')
    print_results(results)


async def compose(addr, media_url, nodes, rate, media_rate, limit, rng, cfg):
    # ── Planning phase (deterministic with --seed) ────────────────────────────
    # Determine text, number of images, and image sizes for every post.
    # Bytes are generated with os.urandom at upload time (content is irrelevant).
    plan = []   # [(user_id, text, [size_bytes, ...])]
    for i in range(nodes):
        for _ in range(rng.randint(cfg.posts_min, cfg.posts_max)):
            text  = _make_text(i, nodes, rng, cfg)
            n     = rng.randint(cfg.media_count_min, cfg.media_max)
            sizes = [_sample_media_size_bytes(rng) for _ in range(n)]
            plan.append((i, text, sizes))

    total_uploads = sum(len(s) for _, _, s in plan)
    print(f'[init] {len(plan)} posts planned, {total_uploads} image uploads')

    sem  = asyncio.Semaphore(limit)
    conn = aiohttp.TCPConnector(limit=limit)

    async with aiohttp.ClientSession(connector=conn) as session:

        print(f'[init] Uploading images at {media_rate} img/s...')

        upload_jobs: list[int] = []   # post_idx for each upload job

        def _upload_coros():
            for post_idx, (_, _, sizes) in enumerate(plan):
                for size in sizes:
                    upload_jobs.append(post_idx)
                    yield upload_media(session, media_url, size)

        upload_results = await _run_at_rate(
            _upload_coros(), media_rate, sem, 'uploaded',
            log_every=500, return_exceptions=True)

        ok_uploads = sum(
            1 for r in upload_results
            if isinstance(r, tuple) and r[0] is not None)
        print(f'  {ok_uploads}/{total_uploads} images uploaded successfully')

        # Map results back to posts
        media_per_post: list[list[tuple[str, str]]] = [[] for _ in plan]
        for post_idx, result in zip(upload_jobs, upload_results):
            if isinstance(result, tuple) and result[0] is not None:
                media_per_post[post_idx].append(result)   # (media_id, media_type)

        print(f'[init] Composing {len(plan)} posts at {rate} req/s...')

        def _compose_coros():
            for post_idx, (user_id, text, _) in enumerate(plan):
                yield _post_compose(session, addr, user_id, text,
                                    media_per_post[post_idx])

        results = await _run_at_rate(
            _compose_coros(), rate, sem, 'posts', log_every=500)

    print(f'  {len(results)} total posts')
    print_results(results)


def get_num_nodes(f):
    return int(f.readline())


def get_edges(f):
    return [line.split() for line in f.readlines()]


def main():
    p = argparse.ArgumentParser(description='Custom social graph initializer.')
    p.add_argument('--seed',            type=int,   default=42)
    p.add_argument('--graph',           type=str,   default='socfb-Reed98')
    p.add_argument('--ip',              type=str,   default='127.0.0.1')
    p.add_argument('--port',            type=int,   default=8080)
    p.add_argument('--rate',            type=float, default=1000.0)
    p.add_argument('--media-rate',      type=float, default=10.0)
    p.add_argument('--limit',           type=int,   default=200)
    p.add_argument('--media-url',       type=str,   default='http://127.0.0.1:8081')
    p.add_argument('--compose',         action='store_true', default=False)
    p.add_argument('--posts-min',       type=int,   default=20)
    p.add_argument('--posts-max',       type=int,   default=20)
    p.add_argument('--text-len-min',    type=int,   default=64)
    p.add_argument('--text-len-max',    type=int,   default=1024)
    p.add_argument('--mentions-max',    type=int,   default=3)
    p.add_argument('--urls-max',        type=int,   default=2)
    p.add_argument('--media-count-min', type=int,   default=1)
    p.add_argument('--media-max',       type=int,   default=5)
    cfg = p.parse_args()

    rng = random.Random(cfg.seed)

    dataset_dir = os.path.join('datasets/social-graph', cfg.graph)
    with open(os.path.join(dataset_dir, f'{cfg.graph}.nodes')) as f:
        nodes = get_num_nodes(f)
    with open(os.path.join(dataset_dir, f'{cfg.graph}.edges')) as f:
        edges = get_edges(f)

    addr = f'http://{cfg.ip}:{cfg.port}'
    loop = asyncio.new_event_loop()

    loop.run_until_complete(register(addr, nodes, cfg.rate, cfg.limit))
    loop.run_until_complete(follow(addr, edges, cfg.rate, cfg.limit))

    if cfg.compose:
        loop.run_until_complete(
            compose(addr, cfg.media_url, nodes, cfg.rate, cfg.media_rate,
                    cfg.limit, rng, cfg))


if __name__ == '__main__':
    main()
