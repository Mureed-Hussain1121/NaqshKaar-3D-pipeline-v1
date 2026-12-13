#!/usr/bin/env sh
# Finds, inside your TRELLIS.2 image, the Python that can import TRELLIS.2 and the TRELLIS.2 folder:
# the two values the worker needs (TRELLIS2_PYTHON and TRELLIS2_REPO in worker/.env).
#   sh naqshkaar-dashboard/worker/inspect_image.sh <your TRELLIS.2 image>
set -u
IMAGE="${1:?usage: inspect_image.sh <image>}"
echo "Inspecting $IMAGE (read-only: nothing in the image is changed) ..."
GPU="--gpus all"
docker run --rm $GPU --entrypoint true "$IMAGE" >/dev/null 2>&1 || {
  echo "(no GPU available to Docker here: inspecting without it; CUDA will show as unavailable)"; GPU=""; }
docker run --rm $GPU --entrypoint sh "$IMAGE" -c '
  repos=$(find / -maxdepth 5 -type d \( -name "TRELLIS.2" -o -name "TRELLIS2" -o -name "trellis2" \) \
          -not -path "/proc/*" -not -path "*/site-packages/*" 2>/dev/null)
  pythons=$( { ls /opt/conda/envs/*/bin/python /opt/conda/bin/python /venv/bin/python /usr/local/bin/python /usr/bin/python3 2>/dev/null; command -v python python3 2>/dev/null; } | xargs -n1 readlink -f 2>/dev/null | sort -u)
  found=0
  for repo in $repos; do
    [ -d "$repo/trellis2" ] || continue
    for py in $pythons; do
      if PYTHONPATH="$repo" "$py" -c "import trellis2.pipelines" >/dev/null 2>&1; then
        echo "FOUND  TRELLIS2_PYTHON=$py"
        echo "       TRELLIS2_REPO=$repo"
        "$py" -c "import torch; print(\"       torch\", torch.__version__, \"CUDA available:\", torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else \"\")" 2>/dev/null
        found=1
      fi
    done
  done
  for d in /root/.cache/huggingface /home/*/.cache/huggingface /models /weights; do
    [ -d "$d" ] && echo "weights folder: $d ($(du -sh "$d" 2>/dev/null | cut -f1))"
  done
  [ "$found" = 1 ] || { echo "NOT FOUND: no python here can import trellis2.pipelines from a TRELLIS.2 folder."; \
                        echo "repo candidates: $repos"; echo "pythons: $pythons"; exit 1; }
'
