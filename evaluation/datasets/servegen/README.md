# Servegen Trace

In order to simulate a realistic workload trace, we provide scripts to generate request traces based on real-world data.

### How to use

Clone ServeGen if you haven't already:

```bash
git clone https://github.com/alibaba/ServeGen.git
```

in ServeGen/clientpool.py, modify the following line to point to the correct data directory:

```python
data_dir = os.path.join("ServeGen/data", category.value, model)
```

Then, proceed with the installation:

```bash
cd ServeGen
pip install -r requirements.txt
pip install .
```

### Generate Trace

The script generates a 24-hour ServeGen trace and summarises the filtered arrivals in `windows_summary.csv`. The default summary window is one hour. `--maximum-rate` sets the peak of the target arrival-rate profile. From this directory, run:

```bash
python3 generate-trace.py
```

Moreover, possible options are:

```bash
  --window-size-seconds WINDOW_SIZE_SECONDS
                        (Integer, default: 60) Summary window length. The script multiplies
                        the value by 60, so 60 produces 3,600-second windows.
  --model {m-small,m-mid,m-large}
                        (String, default: "m-mid") Model to use for the client pool.
  --maximum-rate MAXIMUM_RATE
                        (Float, default: 100.0) Peak target arrival rate in req/s.
  --windows-output WINDOWS_OUTPUT
                        (String, default: "windows_summary.csv") Output file for the generated trace.
```