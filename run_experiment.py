"""Start both Nginx configurations and create a results table and SVG chart."""

from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from benchmark import get_json, measure

ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "results"
BASE_URL = "http://127.0.0.1:8080"


def run_compose(arguments: list[str], nginx_config: str) -> None:
    environment = os.environ.copy()
    environment["NGINX_CONFIG"] = nginx_config
    command = ["docker", "compose", *arguments]
    print("\n$ " + " ".join(command), flush=True)
    subprocess.run(command, cwd=ROOT, env=environment, check=True)


def wait_until_ready(timeout_seconds: int = 90) -> None:
    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            get_json(f"{BASE_URL}/health", timeout=2)
            return
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
            last_error = error
            time.sleep(2)
    raise RuntimeError(f"Service did not become ready. Last error: {last_error}")


def run_mode(mode: str, config: str, requests_count: int, warmup_count: int) -> dict[str, Any]:
    # Remove the named volume so both tests start with an empty cache.
    run_compose(["down", "--volumes", "--remove-orphans"], config)
    run_compose(["up", "--detach", "--build"], config)
    try:
        wait_until_ready()
        before = get_json(f"{BASE_URL}/stats")
        result = measure(f"{BASE_URL}/data", requests_count, warmup_count)
        after = get_json(f"{BASE_URL}/stats")
        result["mode"] = mode
        result["backend_calls"] = after["data_requests"] - before["data_requests"]
        return result
    finally:
        run_compose(["down", "--volumes", "--remove-orphans"], config)


def write_csv(rows: list[dict[str, Any]]) -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    fields = [
        "mode", "requests", "warmup", "mean_ms", "median_ms", "p95_ms",
        "min_ms", "max_ms", "backend_calls", "cache_statuses",
    ]
    with (RESULTS / "results.csv").open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            prepared = dict(row)
            prepared["cache_statuses"] = json.dumps(row["cache_statuses"], ensure_ascii=False)
            writer.writerow({field: prepared.get(field, "") for field in fields})


def write_svg(rows: list[dict[str, Any]]) -> None:
    width, height = 760, 430
    chart_top, chart_bottom = 80, 330
    max_value = max(row["mean_ms"] for row in rows) * 1.2 or 1
    bar_width = 130
    centers = [250, 520]
    bars = []
    for row, center in zip(rows, centers):
        bar_height = row["mean_ms"] / max_value * (chart_bottom - chart_top)
        y = chart_bottom - bar_height
        bars.append(
            f'<rect x="{center - bar_width/2:.1f}" y="{y:.1f}" '
            f'width="{bar_width}" height="{bar_height:.1f}" rx="8" fill="#4776a8" />'
            f'<text x="{center}" y="{y - 12:.1f}" text-anchor="middle" '
            f'font-size="17" fill="#222">{row["mean_ms"]:.2f} ms</text>'
            f'<text x="{center}" y="{chart_bottom + 28}" text-anchor="middle" '
            f'font-size="16" fill="#222">{row["mode"]}</text>'
        )
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">
  <rect width="100%" height="100%" fill="#ffffff"/>
  <text x="{width/2}" y="35" text-anchor="middle" font-size="21" font-family="Arial" fill="#222">Среднее время ответа</text>
  <line x1="110" y1="{chart_bottom}" x2="650" y2="{chart_bottom}" stroke="#777" stroke-width="1"/>
  <line x1="110" y1="{chart_top}" x2="110" y2="{chart_bottom}" stroke="#777" stroke-width="1"/>
  {''.join(bars)}
  <text x="380" y="395" text-anchor="middle" font-size="13" font-family="Arial" fill="#555">Меньше — быстрее. Значения получены при запуске скрипта.</text>
</svg>'''
    (RESULTS / "chart.svg").write_text(svg, encoding="utf-8")


def write_report(rows: list[dict[str, Any]], requests_count: int, warmup_count: int) -> None:
    baseline, cached = rows
    difference = baseline["mean_ms"] - cached["mean_ms"]
    percent = difference / baseline["mean_ms"] * 100 if baseline["mean_ms"] else 0
    if difference > 0:
        conclusion = f"В этом запуске кэширование уменьшило среднее время ответа примерно на {percent:.1f}%."
    elif difference < 0:
        conclusion = f"В этом запуске режим с кэшем оказался медленнее примерно на {abs(percent):.1f}%; повторите эксперимент несколько раз и проверьте нагрузку компьютера."
    else:
        conclusion = "В этом запуске среднее время ответа оказалось одинаковым."

    lines = [
        "# Результаты эксперимента",
        "",
        f"Дата запуска: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"Система: {platform.platform()}",
        f"Python: {platform.python_version()}",
        f"Запросов в каждом варианте: {requests_count}; прогревочных запросов: {warmup_count}.",
        "",
        "| Вариант | Среднее, мс | Медиана, мс | P95, мс | Запросы к приложению | Статусы кэша |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for row in rows:
        statuses = ", ".join(f"{key}: {value}" for key, value in row["cache_statuses"].items()) or "—"
        lines.append(
            f"| {row['mode']} | {row['mean_ms']:.2f} | {row['median_ms']:.2f} | "
            f"{row['p95_ms']:.2f} | {row['backend_calls']} | {statuses} |"
        )
    lines += [
        "",
        "## Краткий вывод",
        "",
        conclusion,
        "",
        "Число обращений к приложению показывает, сколько раз Nginx действительно передал запрос backend-сервису. "
        "В режиме кэширования повторные запросы в течение 30 секунд должны обслуживаться из кэша.",
        "",
        "Это локальный учебный эксперимент. На результат влияют характеристики компьютера, фоновые процессы и число запросов. "
        "Для более надёжного вывода рекомендуется выполнить скрипт несколько раз и сравнить результаты.",
        "",
        "Файлы: `results.csv` — исходные значения; `chart.svg` — диаграмма.",
    ]
    (RESULTS / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Сравнение Nginx без кэша и с кэшем")
    parser.add_argument("--requests", type=int, default=100, help="число измеряемых запросов")
    parser.add_argument("--warmup", type=int, default=5, help="число прогревочных запросов")
    args = parser.parse_args()
    if args.requests < 1 or args.warmup < 0:
        parser.error("--requests должен быть больше 0, --warmup не может быть отрицательным")
    if shutil.which("docker") is None:
        print("Docker не найден. Установите Docker Desktop и запустите его, затем повторите команду.", file=sys.stderr)
        return 2

    RESULTS.mkdir(parents=True, exist_ok=True)
    rows = []
    try:
        rows.append(run_mode("Без кэша", "./nginx/no-cache.conf", args.requests, args.warmup))
        rows.append(run_mode("С кэшем", "./nginx/cache.conf", args.requests, args.warmup))
        write_csv(rows)
        write_svg(rows)
        write_report(rows, args.requests, args.warmup)
    except (subprocess.CalledProcessError, RuntimeError, OSError) as error:
        print(f"Эксперимент не завершён: {error}", file=sys.stderr)
        return 1

    print("\nЭксперимент завершён. Результаты находятся в папке results/:")
    print("- results.csv")
    print("- report.md")
    print("- chart.svg")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
