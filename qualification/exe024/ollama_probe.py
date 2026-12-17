"""Opt-in live Ollama check. Run with python -m qualification.exe024.ollama_probe."""
import argparse
import asyncio
from dataclasses import asdict
import json
from pathlib import Path
import time

from execit import Constraint, Execution, Generation, Message, Request, Target


PROMPT = "Count from one to ten in English, separated by commas. Only output the list."


async def run_probe(model, output, *, transport=None):
    for mode in ("normal", "stream", "cancel"):
        request = Request(
            f"ollama-{mode}", Target("ollama", model, "http://127.0.0.1:11434/v1"),
            (Message("user", PROMPT),), credential=None, constraints=(Constraint.NO_RETRIES,),
            generation=Generation(max_output_tokens=48, temperature=0.0), retry_allowance=0, timeout=180,
        )
        parts = []
        terminals = []

        async def receive(event):
            if event.kind == "terminal":
                terminals.append(event.result)
            elif event.kind == "content":
                parts.append(event.text)
                if mode == "cancel":
                    task.cancel()
                    await asyncio.Event().wait()  # Hold the first fragment until cancellation propagates.

        print(f"{model} / {mode}", flush=True)
        handle = Execution(request, stream=mode != "normal", on_event=receive, _transport=transport)
        started = time.monotonic()
        task = asyncio.create_task(handle.run())
        try:
            result = await task
        except asyncio.CancelledError:
            if mode != "cancel" or not parts or asyncio.current_task().cancelling():
                raise
            result = handle.report
        elapsed = round(time.monotonic() - started, 3)
        passed = (result.reported_model == model and len(result.attempts) == 1
                  and bool(result.content) and not handle.cleanup_incomplete)
        if mode == "cancel":
            passed = passed and result.status == "cancelled" and result.content == "".join(parts)
        else:
            passed = passed and result.status == "completed"
            if mode == "stream":
                passed = passed and result.content == "".join(parts) and terminals == [result]
        row = dict(started=result.started_at.isoformat(), model=model, reported_model=result.reported_model,
                   prompt=PROMPT, mode=mode, status=result.status, passed=passed, seconds=elapsed,
                   content=result.content, finish=result.finish_reason, input_tokens=result.input_usage.value,
                   output_tokens=result.output_usage.value, cleanup_incomplete=handle.cleanup_incomplete,
                   failure=asdict(result.failure) if result.failure else None)
        print(json.dumps(row, ensure_ascii=False), file=output, flush=True)
        print(f"{result.status} in {elapsed}s | {result.content or result.failure}", flush=True)
        if not passed:
            return False
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", help="Exact model name served by the loopback Ollama instance")
    parser.add_argument("--output", type=Path, required=True, help="Append one JSON line per check")
    args = parser.parse_args(argv)
    with args.output.open("a", encoding="utf-8") as output:
        return 0 if asyncio.run(run_probe(args.model, output)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
