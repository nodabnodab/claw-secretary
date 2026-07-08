import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import requests
from openpyxl import Workbook, load_workbook

URL_PATTERN = re.compile(r"https?://[^\s<>\"'|]+", re.IGNORECASE)
SLACK_LINK_PATTERN = re.compile(r"<(https?://[^|>]+)(?:\|([^>]+))?>", re.IGNORECASE)
MAX_URLS = 50
REQUEST_TIMEOUT = 10
URL_COLUMN_NAMES = {"url", "urls", "link", "links", "링크", "주소", "endpoint"}
NAME_COLUMN_NAMES = {"name", "site", "sites", "title", "service", "이름", "사이트", "서비스"}


def normalize_url(raw_url: str) -> str | None:
    url = raw_url.strip().rstrip(".,);]")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return url


def default_site_name(url: str) -> str:
    parsed = urlparse(url)
    host = parsed.netloc or url
    if host.startswith("www."):
        host = host[4:]
    return host


def extract_url_targets_from_text(text: str) -> list[dict]:
    """텍스트/Slack 링크에서 {site_name, url} 목록 추출"""
    found = []
    seen = set()
    source = text or ""

    for match in SLACK_LINK_PATTERN.finditer(source):
        url = normalize_url(match.group(1))
        if not url or url in seen:
            continue
        seen.add(url)
        label = (match.group(2) or "").strip()
        site_name = label or default_site_name(url)
        found.append({"site_name": site_name, "url": url})

    for match in URL_PATTERN.findall(source):
        url = normalize_url(match)
        if not url or url in seen:
            continue
        seen.add(url)
        found.append({"site_name": default_site_name(url), "url": url})

    return found


def extract_urls_from_text(text: str) -> list[str]:
    return [target["url"] for target in extract_url_targets_from_text(text)]


def _cell_looks_like_url(value) -> bool:
    if value is None:
        return False
    text = str(value).strip()
    return text.lower().startswith(("http://", "https://"))


def extract_url_targets_from_xlsx(file_path: str) -> list[dict]:
    workbook = load_workbook(file_path, read_only=True, data_only=True)
    found = []
    seen = set()

    try:
        for sheet_name in workbook.sheetnames:
            sheet = workbook[sheet_name]
            rows = sheet.iter_rows(values_only=True)
            header_row = next(rows, None)
            if not header_row:
                continue

            url_col_indexes = []
            name_col_index = None
            for idx, header in enumerate(header_row):
                if header is None:
                    continue
                header_text = str(header).strip().lower()
                if header_text in URL_COLUMN_NAMES:
                    url_col_indexes.append(idx)
                if header_text in NAME_COLUMN_NAMES and name_col_index is None:
                    name_col_index = idx

            if url_col_indexes:
                for row in rows:
                    for idx in url_col_indexes:
                        if idx >= len(row) or not _cell_looks_like_url(row[idx]):
                            continue
                        url = normalize_url(str(row[idx]))
                        if not url or url in seen:
                            continue
                        seen.add(url)
                        site_name = default_site_name(url)
                        if name_col_index is not None and name_col_index < len(row):
                            raw_name = row[name_col_index]
                            if raw_name is not None and str(raw_name).strip():
                                site_name = str(raw_name).strip()
                        found.append({"site_name": site_name, "url": url})
            else:
                for row in sheet.iter_rows(values_only=True):
                    for value in row:
                        if not _cell_looks_like_url(value):
                            continue
                        url = normalize_url(str(value))
                        if not url or url in seen:
                            continue
                        seen.add(url)
                        found.append({"site_name": default_site_name(url), "url": url})
    finally:
        workbook.close()

    return found


def extract_urls_from_xlsx(file_path: str) -> list[str]:
    return [target["url"] for target in extract_url_targets_from_xlsx(file_path)]


def parse_tc_outcome(status_code, error: str = "") -> tuple[str, str]:
    """QA 판정을 (pass|fail, status_code) 두 값으로 분리"""
    if error:
        error_upper = error.upper()
        if "TIMEOUT" in error_upper:
            return "fail", "TIMEOUT"
        if "CONNECTION" in error_upper or "CONN" in error_upper:
            return "fail", "CONN"
        return "fail", "ERR"

    if status_code is None:
        return "fail", "ERR"

    if status_code < 400:
        return "pass", str(status_code)
    return "fail", str(status_code)


def is_pass_result(result: dict) -> bool:
    return result.get("tc_result") == "pass"


def check_single_url(url: str, site_name: str | None = None) -> dict:
    started = datetime.now()
    result = {
        "site_name": site_name or default_site_name(url),
        "url": url,
        "tc_result": "fail",
        "status_code": "ERR",
        "notes": "",
        "checked_at": started.strftime("%Y-%m-%d %H:%M:%S"),
    }

    try:
        response = requests.get(
            url,
            timeout=REQUEST_TIMEOUT,
            allow_redirects=True,
            headers={"User-Agent": "ClawSecretary-HealthCheck/1.0"},
        )
        tc_result, status_code = parse_tc_outcome(response.status_code)
        result["tc_result"] = tc_result
        result["status_code"] = status_code
        if tc_result == "fail":
            result["notes"] = f"HTTP {response.status_code}"
    except requests.exceptions.Timeout:
        result["notes"] = f"Timeout ({REQUEST_TIMEOUT}s)"
        tc_result, status_code = parse_tc_outcome(None, result["notes"])
        result["tc_result"] = tc_result
        result["status_code"] = status_code
    except requests.exceptions.RequestException as exc:
        result["notes"] = str(exc)
        tc_result, status_code = parse_tc_outcome(None, result["notes"])
        result["tc_result"] = tc_result
        result["status_code"] = status_code

    return result


def check_urls(urls: list[str]) -> list[dict]:
    targets = [{"site_name": default_site_name(url), "url": url} for url in urls]
    return check_url_targets(targets)


def check_url_targets(targets: list[dict]) -> list[dict]:
    unique_targets = []
    seen = set()

    for target in targets:
        url = normalize_url(target.get("url", ""))
        if not url or url in seen:
            continue
        seen.add(url)
        unique_targets.append({
            "site_name": (target.get("site_name") or default_site_name(url)).strip(),
            "url": url,
        })

    limited = unique_targets[:MAX_URLS]
    return [check_single_url(item["url"], item["site_name"]) for item in limited]


def build_report_xlsx(results: list[dict], output_path: str) -> str:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "health_report"
    sheet.append(["Site Name", "URL", "TC Result", "Status Code", "Notes", "Checked At"])

    for row in results:
        sheet.append([
            row["site_name"],
            row["url"],
            row["tc_result"],
            row["status_code"],
            row.get("notes") or "",
            row["checked_at"],
        ])

    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    workbook.close()
    return str(path.resolve())


def format_summary(results: list[dict], total_found: int | None = None) -> str:
    pass_count = sum(1 for row in results if is_pass_result(row))
    fail_count = len(results) - pass_count
    lines = [f"PASS {pass_count}건 / FAIL {fail_count}건 (검진 {len(results)}건)"]

    if total_found and total_found > len(results):
        lines.append(f"URL {total_found}개 중 상위 {MAX_URLS}개만 검진했습니다.")

    failed = [row for row in results if not is_pass_result(row)][:3]
    for row in failed:
        detail = row["notes"] or row["status_code"]
        lines.append(f"• {row['site_name']} — {row['tc_result']} / {row['status_code']} ({detail})")

    return "\n".join(lines)
