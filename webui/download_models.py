"""Populate the Hugging Face cache for the Forecast Anything model catalogs."""

import sys

from huggingface_hub import snapshot_download

from .model_catalog import AVAILABLE_MODELS
from .series_model_catalog import SERIES_MODELS


def main():
    kronos = set()
    for spec in AVAILABLE_MODELS.values():
        kronos.add((spec["model_id"], spec["model_revision"]))
        if "tokenizer_id" in spec:
            kronos.add((spec["tokenizer_id"], spec["tokenizer_revision"]))
    series = {(spec["model_id"], spec["model_revision"]) for spec in SERIES_MODELS.values()}
    # The legacy UI and examples load Kronos repositories without an explicit revision.
    legacy = {(repo_id, "main") for repo_id, _ in kronos}
    downloads = sorted(kronos | series | legacy)
    failures = 0
    for index, (repo_id, revision) in enumerate(downloads, start=1):
        reference = f"{repo_id}@{revision}"
        print(f"[{index}/{len(downloads)}] Downloading {reference}", flush=True)
        try:
            snapshot_download(repo_id=repo_id, revision=revision)
        except (OSError, RuntimeError) as error:
            failures += 1
            print(f"Could not cache {reference}: {error}", file=sys.stderr, flush=True)
        else:
            print(f"Cached {reference}", flush=True)
    if failures:
        print(f"Could not cache {failures} of {len(downloads)} snapshots. Rerun make download-models to retry.",
              file=sys.stderr)
        return 1
    print(f"All {len(downloads)} model and tokenizer snapshots are cached.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
