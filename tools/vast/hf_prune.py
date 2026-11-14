"""Remove old versions (LFS objects no longer referenced by the current revision) from the HF dataset repo.
The private storage limit counts old versions, and every checkpoint sync of a long run leaves one behind.
Usage: python hf_prune.py <repo_id> [--yes]   (without --yes it only lists)"""
import sys
from huggingface_hub import HfApi

repo, yes = sys.argv[1], "--yes" in sys.argv
api = HfApi()
info = api.dataset_info(repo, files_metadata=True)
live = {s.lfs.sha256 for s in info.siblings if s.lfs}
old = [f for f in api.list_lfs_files(repo, repo_type="dataset") if f.file_oid not in live]
print(f"old versions: {len(old)} files, {sum(f.size for f in old) / 1e9:.2f} GB")
if yes and old:
    api.permanently_delete_lfs_files(repo, old, repo_type="dataset")
    print("deleted")
