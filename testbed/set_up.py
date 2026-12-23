"""Prepare one run before capture, then execute it when the shell signals."""

import argparse
import json
import os
import runpy
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from attachment_tools import (AttachmentStore, ReadAttachment, ViewAttachmentImage,
                              TranscribeAttachmentAudio, attachment_prompt, initial_attachment_prompt)
from smolagents import CodeAgent, OpenAIServerModel, DuckDuckGoSearchTool, VisitWebpageTool

# start.sh runs this process in the UE network namespace: all traffic leaves via oaitun_ue1.
LLM_URL = os.getenv("LLM_URL", "http://127.0.0.1:11434/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "qwen3-vl:30b-a3b-instruct")
PROXY_URL = os.getenv("PROXY_URL", "")  # optional: web tools via mitmproxy in the data network
VISION = os.getenv("VISION", "0") == "1"
MAX_STEPS = int(os.getenv("MAX_STEPS", "10"))
# CPU inference is slow: a long timeout and no retries, so each LLM call appears once in the capture.
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "1800"))
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "4096"))
MAX_PRINT_CHARS = int(os.getenv("MAX_PRINT_CHARS", "4000"))
# smolagents' sandbox only allows a few stdlib modules by default: add data-processing ones
# (no network modules, so web traffic keeps going through the tools).
AUTHORIZED_IMPORTS = os.getenv(
    "AUTHORIZED_IMPORTS",
    "pandas,numpy,io,json,csv,fractions,decimal,string,textwrap,calendar,openpyxl",
).split(",")


def save_run_answer(prepared, run_id, prompt, result, output_path, error=None):
    """Append the answer after capture stops; retain earlier batches/reruns."""
    entry = {
        "run_id": run_id,
        "task_id": prepared.get("task_id"),
        "level": prepared.get("level"),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "question": prepared["prompt"],
        "prompt_sent": prompt,
        "attachments": prepared.get("attachment_metadata", {}),
        "attachment_manifest": prepared.get("attachment_manifest", []),
        "attachment_input_mode": "files_and_images" if VISION else "files_only",
        "agent_type": "CodeAgent",
        "model": LLM_MODEL,
        "agent_answer": str(result) if result is not None else None,
        "expected_answer": prepared.get("expected_answer"),
        "status": "failed" if error is not None else "completed",
        "error": error,
    }
    with Path(output_path).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def save_agent_steps(agent, output_path):
    """Per-step ground truth (timing, tokens, tool calls) to align with the pcap."""
    with Path(output_path).open("w", encoding="utf-8") as handle:
        for step in agent.memory.steps:
            timing = getattr(step, "timing", None)
            usage = getattr(step, "token_usage", None)
            error = getattr(step, "error", None)
            handle.write(json.dumps({
                "type": type(step).__name__,
                "step": getattr(step, "step_number", None),
                "start_time": getattr(timing, "start_time", None),
                "end_time": getattr(timing, "end_time", None),
                "input_tokens": getattr(usage, "input_tokens", None),
                "output_tokens": getattr(usage, "output_tokens", None),
                "tool_calls": [call.name for call in getattr(step, "tool_calls", None) or []],
                "code_action": getattr(step, "code_action", None),
                "error": str(error) if error else None,
            }, ensure_ascii=False, default=str) + "\n")


class LlmHttpLog:
    """httpx event hooks: one record per LLM request with sizes and timing."""

    def __init__(self, path):
        self.handle = Path(path).open("a", buffering=1, encoding="utf-8")
        self.started = {}

    def on_request(self, request):
        self.started[id(request)] = time.time()

    def on_response(self, response):
        request = response.request
        t_start = self.started.pop(id(request), None)
        self.handle.write(json.dumps({
            "url": str(request.url), "method": request.method, "status": response.status_code,
            "request_body_bytes": len(request.content),
            "response_content_length": response.headers.get("content-length"),
            "t_start": t_start, "t_response_headers": time.time(),
        }) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=int)
    parser.add_argument("number_of_prompts", type=int)
    parser.add_argument("control_dir", type=Path)
    parser.add_argument("--run-dir", type=Path, required=True, help="Per-task output directory")
    parser.add_argument("--answers", type=Path, required=True, help="Session agent_answers.jsonl")
    args = parser.parse_args()
    os.environ["AGENT_RUN_ID"] = str(args.index)

    try:
        execute_run(args)
    finally:
        shutil.rmtree(args.control_dir / "attachments", ignore_errors=True)


def execute_run(args):
    # prepare_prompt.py already ran in the host namespace (downloads must not cross the RAN).
    prepared = json.loads((args.control_dir / "prepared.json").read_text(encoding="utf-8"))

    manifest = prepared.get("attachment_manifest", [])
    store = AttachmentStore(manifest)
    prompt = (prepared["prompt"]
              + attachment_prompt(manifest, VISION) + initial_attachment_prompt(store))
    images = store.initial_images() if VISION else []

    if PROXY_URL:
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            os.environ[name] = PROXY_URL
        os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"
    tools = [DuckDuckGoSearchTool(proxy=PROXY_URL or None), VisitWebpageTool()]
    if manifest:
        tools.extend([ReadAttachment(store), TranscribeAttachmentAudio(store)])
        if VISION:
            tools.append(ViewAttachmentImage(store))

    http_log = LlmHttpLog(args.run_dir / "llm_http.jsonl")
    # The LLM is reached directly (trust_env=False ignores the proxy variables).
    llm_http = httpx.Client(trust_env=False, timeout=LLM_TIMEOUT,
                            event_hooks={"request": [http_log.on_request],
                                         "response": [http_log.on_response]})
    model = OpenAIServerModel(
        model_id=LLM_MODEL,
        api_base=LLM_URL,
        api_key="not-needed",
        flatten_messages_as_text=not VISION,
        client_kwargs={"http_client": llm_http, "max_retries": 0},
        max_tokens=LLM_MAX_TOKENS,
    )
    agent = CodeAgent(
        tools=tools,
        model=model,
        max_steps=MAX_STEPS,
        max_print_outputs_length=MAX_PRINT_CHARS,
        additional_authorized_imports=AUTHORIZED_IMPORTS,
        step_callbacks=[store.attach_visual_observations],
    )

    print("\nTOOLS AVAILABLE:")
    for tool_name in agent.tools:
        print(tool_name)
    print(f"\n{'=' * 60}")
    print(f"RUNNING GAIA EXAMPLE {args.index} ({args.number_of_prompts} in this batch)")
    print(f"{'=' * 60}")
    print("\nPROMPT:")
    print(prompt, flush=True)

    (args.control_dir / "ready").touch()
    while not (args.control_dir / "start").exists():
        if not args.control_dir.exists():
            sys.exit("start.sh is gone (control directory removed)")
        time.sleep(0.02)

    def finish_capture():
        (args.control_dir / "agent_done").touch()
        while not (args.control_dir / "capture_stopped").exists():
            if not args.control_dir.exists():
                return
            time.sleep(0.01)

    def save_result(result, error=None):
        save_run_answer(prepared, args.index, prompt, result, args.answers, error)
        save_agent_steps(agent, args.run_dir / "agent_steps.jsonl")

    runpy.run_path(
        str(Path(__file__).with_name("run_agent.py")),
        init_globals={"agent": agent, "prompt": prompt, "images": images, "finish_capture": finish_capture,
                      "save_result": save_result},
        run_name="__main__",
    )


if __name__ == "__main__":
    main()
