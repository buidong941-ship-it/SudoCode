"""Exercise both memory modes on the public sample without model credentials."""
import json
import os
from pathlib import Path
import subprocess
import sys

root = Path(__file__).resolve().parents[1]
out = Path(os.environ.get("OUT") or root / "runs/smoke").resolve()
out.mkdir(parents=True, exist_ok=True)
# Explicit overrides take precedence over the caller's profile and .env.
env = dict(os.environ, RUN_PROFILE="ci", ARCH="", UNDERSTANDING="", PLANNER_VARIANT="b1",
           PII_NER="0", RAG_MODE="bm25", LLM_CACHE="off", DATABASE_URL="sqlite:///" + (out / "memory.db").as_posix(),
           DEEPSEEK_API_KEY="", TYPESAFE_API_KEY="", QWEN_API_KEY="", SUMMARY_BACKEND="template", HANDOFF_SUMMARY="template",
           SUITE_CONFIGS="", SUITE_ROUTER="", SUITE_EXTRACTOR="", UNDERSTANDING_GUIDANCE_DIR="",
           PLANNER_GUIDANCE_DIR="", IMPROVE_DIR="", PYTHONIOENCODING="utf-8")
subprocess.run([sys.executable, "scripts/run_suite.py", "--sets", "sample", "--router", "rules",
                "--generator", "offline", "--extractor", "rules", "--transport", "mcp",
                "--serve", "never", "--workers", "1", "--out", str(out)], cwd=root, env=env, check=True)
for config in ("full", "baseline_no_memory"):
    trace = out / "sample" / (config + ".jsonl")
    rows = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    if len(rows) != 39 or len({r["scenario_id"] for r in rows}) != 7 or any("error" in r for r in rows):
        sys.exit(f"Incomplete sample or runtime errors in {trace}")
print("PASS: 7 scenarios and 39 turns per configuration")
