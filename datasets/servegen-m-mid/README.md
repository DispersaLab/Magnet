# Servegen m-mid Trace

In order to simulate a realistic workload trace, we provide scripts to generate request traces based on real-world data.

### Generate Trace

This script uses ServeGen to generate a request trace based on real-world data. From the generated dataset, it produces a 24-hour trace simulating realistic user behavior. The trace is divided into 60-second windows (each representing one hour of real time) with varying arrival rates, modeled as piecewise constant Poisson processes, to mimic fluctuating demand throughout the day. To generate the trace, customize 'generate-trace.py' and run:

```bash
python3 generate-trace.py
```

Moreover, possible options are:

```bash
  --window-size-seconds WINDOW_SIZE_SECONDS
                        (Integer, default: 60) Size of the time window in seconds.
  --model {m-small,m-mid,m-large}
                        (String, default: "m-mid") Model to use for the client pool.
  --maximum-rate MAXIMUM_RATE
                        (Float, default: 100.0) Maximum request rate in req/s.
  --windows-output WINDOWS_OUTPUT
                        (String, default: "windows_summary.csv") Output file for the generated trace.
```

#### How to use

Clone ServeGen if you haven't already:

```bash
git clone https://github.com/alibaba/ServeGen.git
```

in servegen/clientpool.py, modify the following line to point to the correct data directory:

```python
    data_dir = os.path.join("deps/ServeGen/data", category.value, model)
```

Then, proceed with the installation:

```bash
cd ServeGen
pip install -r requirements.txt
pip install .
```