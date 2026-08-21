#!/usr/bin/env python3
"""
Prepare a resolved magnet config file.

Downloads (or locates) the HuggingFace tokenizer for the given model and
substitutes environment variables in the config template, writing the result
to a temporary output file ready for use by magnet-bin.

Usage:
    python3 prepare_config.py \
        --model openai/gpt-oss-20b \
        --config config/magnet.yaml \
        --out /tmp/magnet-config-${SLURM_JOB_ID}.yaml \
        [--hf-cache-dir /path/to/hf_cache] \
        [--load-penalty 0.01]
"""

import argparse
import os
import string
import sys


def locate_or_download(model_id: str, cache_dir: str | None) -> tuple[str, str]:
    """
    Return (tokenizer_path, tokenizer_config_path) for the given model.

    Uses the HuggingFace Hub to locate/download the tokenizer files.
    If the files are already in the cache (e.g. because usagi downloaded the
    full model on this NFS volume) they are returned immediately without
    network access.
    """
    try:
        from huggingface_hub import hf_hub_download
    except ImportError:
        print("ERROR: huggingface_hub is not installed. Run: pip install huggingface_hub",
              file=sys.stderr)
        sys.exit(1)

    kwargs = {}
    if cache_dir:
        kwargs["cache_dir"] = cache_dir

    tokenizer_path = hf_hub_download(
        repo_id=model_id,
        filename="tokenizer.json",
        **kwargs,
    )
    tokenizer_config_path = hf_hub_download(
        repo_id=model_id,
        filename="tokenizer_config.json",
        **kwargs,
    )
    return tokenizer_path, tokenizer_config_path


def substitute_config(template_path: str, env: dict[str, str]) -> str:
    """
    Substitute ${VAR} placeholders in the YAML template.

    Only substitutes the variables provided in `env`; unknown placeholders
    are left as-is so that YAML can flag them if needed.
    """
    with open(template_path) as f:
        content = f.read()

    # Use safe_substitute so unrecognised ${...} are left intact.
    return string.Template(content).safe_substitute(env)


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--model",        required=True, help="HuggingFace model ID (e.g. openai/gpt-oss-20b)")
    p.add_argument("--config",       required=True, help="Path to the YAML config template")
    p.add_argument("--out",          required=True, help="Output path for the resolved config")
    p.add_argument("--hf-cache-dir", default=None,  help="HuggingFace cache directory (e.g. ${STORAGE_PATH}/hf_cache)")
    p.add_argument("--load-penalty", default="0.01", help="LOAD_PENALTY value for the plugin (default: 0.01)")
    args = p.parse_args()

    print(f"Locating tokenizer for model: {args.model}")
    if args.hf_cache_dir:
        print(f"  Using HF cache: {args.hf_cache_dir}")

    tokenizer_path, tokenizer_config_path = locate_or_download(
        args.model, args.hf_cache_dir
    )
    print(f"  tokenizer.json       : {tokenizer_path}")
    print(f"  tokenizer_config.json: {tokenizer_config_path}")

    tokenizer_dir = os.path.abspath(args.hf_cache_dir)

    env = {
        "LOAD_PENALTY":          args.load_penalty,
        "TOKENIZER_PATH":        tokenizer_path,
        "TOKENIZER_CONFIG_PATH": tokenizer_config_path,
        "TOKENIZER_DIR":         tokenizer_dir,
    }

    resolved = substitute_config(args.config, env)

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as f:
        f.write(resolved)
    print(f"Config written to: {args.out}")


if __name__ == "__main__":
    main()
