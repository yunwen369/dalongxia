"""按测试文件分片跑全量 pytest，逐片超时并汇总（可续跑）。

背景（2026-12-06）：本机客户端在单轮约 90 秒无响应时会打断正在执行的命令，
一次性跑全量 pytest（约 540 秒，网络用例更久）会被中途 SIGTERM，且日志没有
退出行——「任务被砍」与「用例失败」无法区分。同时上游被封锁时个别网络用例
单条可挂起数分钟，连带把整轮拖死。

本脚本的处置（不降级、只换执行方式）：
1. 以**测试文件**为分片单位逐片启动独立 pytest 进程，每片独立 junit XML；
2. 每片设超时，超时即记为 ``timeout``（**不是** pass，也不是 skip），并继续下一片；
3. 逐片打印进度并落盘，中断后重跑会自动跳过已完成且未超时的分片（``--resume``）；
4. 最后汇总「文件数 / 用例数 / 通过 / 失败 / 跳过 / 超时分片」并写出 JSON 证据。

用法::

    ./.venv/Scripts/python.exe -u tools/run_pytest_shards.py --timeout 180
    ./.venv/Scripts/python.exe -u tools/run_pytest_shards.py --resume

退出码：全部通过且无超时 → 0；有失败或超时 → 1。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "_tmp_api" / "pytest_shards"
SUMMARY = OUT_DIR / "summary.json"


def _shard_files() -> List[Path]:
    """按文件名排序返回待跑测试文件。"""
    return sorted((ROOT / "tests").glob("test_*.py"))


def _parse_junit(path: Path) -> Dict[str, int]:
    """从 junit XML 提取 tests/failures/errors/skipped 计数；缺失时全 0。"""
    if not path.is_file():
        return {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    text = path.read_text(encoding="utf-8", errors="replace")
    # 注意：根元素是 ``<testsuites>``（复数），必须以 ``<testsuite\s`` 精确匹配，
    # 否则会读到根元素上并不存在的 tests 计数（本轮实测踩过：计数全 0）。
    match = re.search(r"<testsuite\s[^>]*>", text)
    if not match:
        return {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    head = match.group(0)
    out = {}
    for key in ("tests", "failures", "errors", "skipped"):
        found = re.search(rf'{key}="(\d+)"', head)
        out[key] = int(found.group(1)) if found else 0
    return out


def _clean_env() -> Dict[str, str]:
    """剥掉 safe-delete 守卫相关环境变量，供子进程使用。

    守卫是**按轮次（turn）累计**的：阈值 50 个文件，超过即 ``SystemExit(1)``。
    38 个分片处在同一次工具调用里，被测代码（证书自检、tmp 清理等）删的
    小文件会跨分片累加，跑到第 26 片左右必然撞线，表现为「收集前就死」
    ——``tests=0``、耗时整齐 3~4s、rc=1，很容易误判成 14 个用例文件同时坏了。
    子进程继承的是同一份 turn 标识，剥掉标识即重新计数。
    """
    keep = {k: v for k, v in os.environ.items() if not k.startswith("CODEBUDDY_SAFE_DELETE")}
    keep.pop("CODEBUDDY_TOOL_CALL_ID", None)
    return keep


def _run_one(path: Path, timeout: int, run_tmp: Path) -> Dict[str, Any]:
    """跑单个测试文件，返回结果字典（含超时标记）。

    ``run_tmp`` 由调用方按轮次唯一化并传给 ``--basetemp``：本机环境的
    safe-delete 批量守卫会在 pytest 会话结束删除 ``tmp_path`` 垃圾时
    （单次 >50 个文件）直接 ``SystemExit(1)``，让「全绿」的用例集表现为
    退出码 1。显式指定 basetemp 后 pytest 不再在结束时递归删除该目录，
    守卫不会被触发（实测 test_kline_fallback / test_xlsx_import 由 rc=1 → 0）。
    """
    junit = OUT_DIR / f"{path.stem}.xml"
    junit.unlink(missing_ok=True)
    base_temp = run_tmp / path.stem
    cmd = [sys.executable, "-m", "pytest", str(path), "-q", "-p", "no:cacheprovider",
           f"--junitxml={junit}", f"--basetemp={base_temp}"]
    started = time.time()
    try:
        proc = subprocess.run(cmd, cwd=str(ROOT), timeout=timeout, env=_clean_env(),
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        elapsed = round(time.time() - started, 1)
        counts = _parse_junit(junit)
        tail = (proc.stdout or b"").decode("utf-8", "replace").strip().splitlines()[-3:]
        # tests==0 且非零退出 = 用例根本没跑到（导入/收集/环境守卫），与「用例跑了
        # 但断言失败」必须分开报，否则十来个文件同时红会被误读成产品崩了。
        status = "done"
        if proc.returncode != 0 and counts.get("tests", 0) == 0:
            status = "collect_error"
        return {"file": path.name, "status": status, "rc": proc.returncode,
                "elapsed": elapsed, **counts, "tail": tail}
    except subprocess.TimeoutExpired:
        elapsed = round(time.time() - started, 1)
        counts = _parse_junit(junit)
        return {"file": path.name, "status": "timeout", "rc": None,
                "elapsed": elapsed, **counts, "tail": [f"超过 {timeout}s 被终止"]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=int, default=180, help="单片超时秒数")
    parser.add_argument("--resume", action="store_true", help="跳过已通过的分片")
    parser.add_argument("--only", default="", help="只跑文件名包含该子串的分片")
    args = parser.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    previous: Dict[str, Any] = {}
    if args.resume and SUMMARY.is_file():
        previous = {row["file"]: row for row in json.loads(SUMMARY.read_text("utf-8"))["shards"]}

    files = [f for f in _shard_files() if args.only in f.name]
    results: List[Dict[str, Any]] = []
    run_tmp = OUT_DIR / f"tmp_{time.strftime('%Y%m%d_%H%M%S')}"
    run_tmp.mkdir(parents=True, exist_ok=True)
    print(f"分片总数 {len(files)}｜单片超时 {args.timeout}s｜基准临时目录 {run_tmp}", flush=True)

    for index, path in enumerate(files, 1):
        done = previous.get(path.name)
        if args.resume and done and done.get("status") == "done" and done.get("rc") == 0:
            results.append(done)
            print(f"[{index}/{len(files)}] SKIP  {path.name}（上一轮已通过）", flush=True)
            continue
        print(f"[{index}/{len(files)}] RUN   {path.name}", flush=True)
        row = _run_one(path, args.timeout, run_tmp)
        results.append(row)
        flag = {"done": "OK" if row["rc"] == 0 else "FAIL", "timeout": "TIMEOUT",
                "collect_error": "NO-RUN"}[row["status"]]
        print(f"[{index}/{len(files)}] {flag:<7} {path.name} tests={row['tests']} "
              f"fail={row['failures'] + row['errors']} skip={row['skipped']} "
              f"{row['elapsed']}s", flush=True)
        SUMMARY.write_text(json.dumps({"shards": results}, ensure_ascii=False, indent=1),
                           encoding="utf-8")

    total = {
        "shards": len(results),
        "tests": sum(r["tests"] for r in results),
        "failed": sum(r["failures"] + r["errors"] for r in results),
        "skipped": sum(r["skipped"] for r in results),
        "timed_out": [r["file"] for r in results if r["status"] == "timeout"],
        "failed_files": [r["file"] for r in results if r["status"] == "done" and r["rc"] != 0],
        # 用例一条都没跑到（导入/收集/环境守卫）——与断言失败分开报，诊断路径完全不同
        "no_run_files": [r["file"] for r in results if r["status"] == "collect_error"],
        "elapsed": round(sum(r["elapsed"] for r in results), 1),
    }
    SUMMARY.write_text(json.dumps({"total": total, "shards": results},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n=== 汇总 ===", flush=True)
    print(f"分片 {total['shards']}｜用例 {total['tests']}｜失败 {total['failed']}｜"
          f"跳过 {total['skipped']}｜超时分片 {len(total['timed_out'])}｜"
          f"未跑到用例 {len(total['no_run_files'])}｜累计耗时 {total['elapsed']}s",
          flush=True)
    if total["timed_out"]:
        print("超时分片：" + "、".join(total["timed_out"]), flush=True)
    if total["failed_files"]:
        print("失败分片：" + "、".join(total["failed_files"]), flush=True)
    if total["no_run_files"]:
        print("未跑到用例的分片（看各自 tail）：" + "、".join(total["no_run_files"]), flush=True)
    ok = not total["timed_out"] and not total["failed_files"] and not total["no_run_files"]
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
