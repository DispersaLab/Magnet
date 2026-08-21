#!/usr/bin/env python3
import argparse
import asyncio
import aiohttp
import time
import os

async def fetch(session, url, payload, results, output_dir, request_id):
    start_time = time.perf_counter()
    status = 0
    try:
        # Use data=payload since we are passing a pre-dumped JSON string
        async with session.post(
            url, 
            data=payload, 
            headers={
                'Content-Type': 'application/json', 
                'Accept-Encoding': 'gzip, deflate'
            }
        ) as response:
            content = await response.read()
            status = response.status
            
            # Save the file if the request was successful
            if status == 200:
                file_path = os.path.join(output_dir, f"output_{request_id}.png")
                # Write binary content to file
                with open(file_path, 'wb') as f:
                    f.write(content)
                    
    except Exception as e:
        status = 0 # Consider 0 as a network error/timeout
        
    end_time = time.perf_counter()
    results.append({
        'latency': (end_time - start_time) * 1000, # Convert to ms
        'status': status
    })

async def run_load_test(url, payload_file, rate, duration, output_dir):
    # Read the payload as a string to avoid parsing/dumping overhead on every request
    with open(payload_file, 'r') as f:
        payload = f.read()
    
    results = []
    timeout = aiohttp.ClientTimeout(total=120)
    
    print(f"[load_generator] Starting test: {rate} req/s for {duration} seconds...")
    print(f"[load_generator] Saving outputs to: {output_dir}")
    
    async with aiohttp.ClientSession(timeout=timeout) as session:
        tasks = []
        start_time = time.perf_counter()
        sleep_interval = 1.0 / rate
        next_req_time = start_time
        request_count = 1
        
        while time.perf_counter() - start_time < duration:
            now = time.perf_counter()
            if now >= next_req_time:
                tasks.append(asyncio.create_task(
                    fetch(session, url, payload, results, output_dir, request_count)
                ))
                next_req_time += sleep_interval
                request_count += 1
            else:
                await asyncio.sleep(max(0, next_req_time - now))
                
        # Wait for all in-flight requests to finish
        print("[load_generator] Test finished, waiting for in-flight requests...")
        if tasks:
            await asyncio.gather(*tasks)
            
    return results

def print_metrics(results):
    latencies = [r['latency'] for r in results if r['status'] == 200]
    errors = len([r for r in results if r['status'] != 200])
    
    print("\n" + "="*30)
    print("       LOAD TEST RESULTS")
    print("="*30)
    print(f"Total Requests: {len(results)}")
    print(f"Successful:     {len(latencies)}")
    print(f"Errors:         {errors}")
    
    if not latencies:
        print("\nNo successful requests to calculate latencies.")
        return
        
    latencies.sort()
    
    def p(percentile):
        index = int(percentile / 100.0 * len(latencies))
        return latencies[min(index, len(latencies)-1)]

    mean_lat = sum(latencies) / len(latencies)
    
    print("\n--- Latency Metrics (ms) ---")
    print(f"Min:    {latencies[0]:.2f}")
    print(f"Mean:   {mean_lat:.2f}")
    print(f"p50:    {p(50):.2f}")
    print(f"p90:    {p(90):.2f}")
    print(f"p95:    {p(95):.2f}")
    print(f"p99:    {p(99):.2f}")
    print(f"Max:    {latencies[-1]:.2f}")
    print("==============================\n")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Async Load Generator")
    parser.add_argument("--url", required=True, help="Target URL")
    parser.add_argument("--payload", required=True, help="Path to JSON payload file")
    parser.add_argument("--rate", type=float, required=True, help="Arrival rate (requests per second)")
    parser.add_argument("--duration", type=float, required=True, help="Duration of the test in seconds")
    parser.add_argument("--output-dir", required=True, help="Directory to save output images")
    args = parser.parse_args()

    # Create the output directory if it doesn't exist
    os.makedirs(args.output_dir, exist_ok=True)

    results = asyncio.run(run_load_test(args.url, args.payload, args.rate, args.duration, args.output_dir))
    print_metrics(results)