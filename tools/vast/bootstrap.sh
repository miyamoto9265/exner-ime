#!/bin/bash
# vast.ai onstart field: fetch the real onstart script from the private HF repo and run it.
pip install -q -U "huggingface_hub[hf_xet]" && \
hf download ${HF_REPO:-miyamoto9265/exner-broca-train} code/broca_onstart.sh --repo-type dataset --local-dir /workspace/boot && \
bash /workspace/boot/code/broca_onstart.sh
