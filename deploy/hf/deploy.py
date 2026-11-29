"""Create/update the Hugging Face Space that runs the live engine + dashboard (called by GitHub Actions)."""
import os
import shutil
import tempfile
from pathlib import Path

from huggingface_hub import HfApi

ROOT = Path(__file__).resolve().parents[2]
api = HfApi(token=os.environ["HF_TOKEN"])
user = api.whoami()["name"]
repo = f"{user}/spreadgrid-live"
api.create_repo(repo, repo_type="space", space_sdk="docker", exist_ok=True, private=False)
tmp = Path(tempfile.mkdtemp())
shutil.copytree(ROOT / "spreadgrid", tmp / "spreadgrid", ignore=shutil.ignore_patterns("__pycache__"))
shutil.copytree(ROOT / "config", tmp / "config")
(tmp / "data/universe").mkdir(parents=True)
shutil.copy(ROOT / "data/universe/close_1d.csv", tmp / "data/universe/close_1d.csv")
(tmp / "results").mkdir()
for f in ("multi_book.json", "intraday_study.json"):
    if (ROOT / "results" / f).exists():
        shutil.copy(ROOT / "results" / f, tmp / "results" / f)
shutil.copy(ROOT / "deploy/hf/Dockerfile", tmp / "Dockerfile")
shutil.copy(ROOT / "deploy/hf/README.md", tmp / "README.md")
for k in ("DASH_USER", "DASH_PASSWORD"):
    if os.environ.get(k):
        api.add_space_secret(repo, k, os.environ[k])
api.upload_folder(repo_id=repo, repo_type="space", folder_path=str(tmp), commit_message="deploy from GitHub")
host = repo.replace("/", "-").replace("_", "-").lower()
print(f"SPACE https://huggingface.co/spaces/{repo}")
print(f"APP   https://{host}.hf.space/live")
Path("results").mkdir(exist_ok=True)
Path("results/hf_space.txt").write_text(f"https://{host}.hf.space/live\nhttps://huggingface.co/spaces/{repo}\n")
