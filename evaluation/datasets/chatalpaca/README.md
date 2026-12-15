# ChatAlpaca Dataset

Multi-turn conversation dataset used in the KV-cache routing experiments. For the mixed-turn replay with ServeGen arrivals, see the [ChatAlpaca comparison](../../experiments/artifact-3/comparison-chatalpaca/README.md#workflow---trace-generation).

## Download

```bash
wget https://raw.githubusercontent.com/icip-cas/ChatAlpaca/refs/heads/main/data/chatalpaca-20k.json
```

## Generate the Multi-turn Dataset (Artifact 3 — Lambda Values)

For the Lambda values experiment, the script replays conversations turn by turn: all first turns in the first iteration, all second turns in the second, and so on. The `generate_conversation.py` script processes the raw JSON, applies a chat template, and produces a turn-based directory structure with sharded CSVs.

### Usage

```bash
python generate_conversation.py \
  --model <hf-model-id> \
  [--input-file chatalpaca-20k.json] \
  [--output-file output.csv] \
  [--sample-size N] \
  [--shards K] \
  [--seed 42] \
  [--min-output-tokens 10]
```

### Arguments

| Argument              | Required | Default               | Description                                                          |
|-----------------------|----------|-----------------------|----------------------------------------------------------------------|
| `--model`             | yes      | —                     | Hugging Face model ID used to apply the chat template                |
| `--input-file`        | no       | `chatalpaca-20k.json` | Path to the downloaded input JSON file                               |
| `--output-file`       | no       | `output.csv`          | Path for the flat CSV                                                |
| `--sample-size`       | no       | all                   | Number of conversations to sample randomly                           |
| `--shards`            | no       | `1`                   | Number of CSV shards per turn directory                              |
| `--seed`              | no       | `42`                  | Random seed for reproducible sampling                                |
| `--min-output-tokens` | no       | `10`                  | Minimum output tokens per assistant response                         |

### Example

```bash
python generate_conversation.py \
  --model openai/gpt-oss-20b \
  --input-file chatalpaca-20k.json \
  --sample-size 5000 \
  --shards 4
```

### Output

The script creates a `dataset_tmp/` directory with one subdirectory per turn:

```text
dataset_tmp/
  1_turn/
    shard_1.csv
    shard_2.csv
    ...
  2_turn/
    shard_1.csv
    ...
  ...
```

Each CSV contains the columns `id`, `uuid`, `prompt`, `output_tokens_count`, where `prompt` already has the chat template applied and accumulates all turns up to that point.

The script also saves a `dataset_turn_statistics.pdf` plot with per-turn request counts and input token distributions, and prints detailed token statistics to stdout.
