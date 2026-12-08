#!/usr/bin/env python3
"""把 CHANGELOG.md 同步进桌面那份「更新日志.docx」的版本表。

设计原则：
- CHANGELOG.md 是唯一源头，docx 只是它的派生物，永远不反向写回。
- 只做增量：已有版本行默认不动（避免覆盖手工润色过的措辞），
  只补 CHANGELOG 里有、docx 里还没有的版本；--force 才重写已有行。
- 新版本行按语义化版本号插入到正确位置，不依赖插入顺序。
- 任何失败都返回非零退出码，但不抛异常栈（钩子里要可读）。

用法：
    python tools/changelog_sync.py              # 同步（无变化则什么都不写）
    python tools/changelog_sync.py --check      # 只检查滞后，滞后返回 1
    python tools/changelog_sync.py --dry-run    # 只报告将要做的事
    python tools/changelog_sync.py --force      # 连已有版本行一起重写
    python tools/changelog_sync.py --docx /path/to/x.docx
"""

from __future__ import annotations

import argparse
import copy
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CHANGELOG = ROOT / "CHANGELOG.md"
DEFAULT_DOCX = Path(
    os.environ.get(
        "CHANGELOG_DOCX",
        str(Path.home() / "Desktop" / "Prompt Assistant" / "Prompt Assistant 更新日志.docx"),
    )
)

BULLET_PREFIX = "• "
# 版本标题：## v0.3.0 — 2026-12-08 （日期与破折号都可能缺失）
HEADING_RE = re.compile(r"^##\s+v?(\d+\.\d+\.\d+)\s*(?:[—–-]\s*(\d{4}-\d{2}-\d{2}))?\s*$")
ITEM_RE = re.compile(r"^-\s+(.*\S)\s*$")
SENTENCE_SPLIT = re.compile(r"(?<=[.!?。！？])\s*")
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


# --------------------------------------------------------------------------- 解析


@dataclass
class Version:
    version: str
    date: str = ""
    bullets: list[str] = field(default_factory=list)

    @property
    def key(self) -> tuple[int, ...]:
        return tuple(int(x) for x in self.version.split("."))


def _has_cjk(text: str) -> bool:
    return bool(CJK_RE.search(text))


def _split_bilingual(text: str) -> tuple[str, str]:
    """把「英文。中文。」混排切成 (英文, 中文)。按句判语言，不按位置猜。"""
    en, zh = [], []
    for sentence in SENTENCE_SPLIT.split(text):
        sentence = sentence.strip()
        if not sentence:
            continue
        (zh if _has_cjk(sentence) else en).append(sentence)
    return " ".join(en), "".join(zh)


def _join(label: str, body: str, sep: str) -> str:
    if label and body:
        return f"{label}{sep}{body}"
    return label or body


def format_bullet(item: str) -> str:
    """把 CHANGELOG 的一条 `- **Eng / 中文** — 正文` 变成表里的一行要点。

    目标形态：`• 中文标签：中文正文 / English label: English body`
    中英排序沿用项目约定（表里中文在前、英文在后）。
    """
    item = item.replace("**", "").strip()

    label, body = "", item
    for dash in (" — ", " – ", " -- "):
        if dash in item:
            label, body = item.split(dash, 1)
            break

    # 标签不是「英文 / 中文」这种双语对时，当成单语前缀直接拼正文
    if label and " / " not in label:
        sep = "：" if _has_cjk(body) else " — "
        return BULLET_PREFIX + f"{label}{sep}{body.strip()}"

    en_label, zh_label = "", label.strip()
    if " / " in label:
        en_part, zh_part = label.split(" / ", 1)
        en_label, zh_label = en_part.strip(), zh_part.strip()

    en_body, zh_body = _split_bilingual(body.strip())
    left = _join(zh_label, zh_body, "：")
    right = _join(en_label, en_body, ": ")

    if not left:
        left = right or item
    if not right or right == left:
        return BULLET_PREFIX + left
    if not _has_cjk(left):
        # 中文半段缺失：用破折号连起来，别拼出一个空的「：/」
        return BULLET_PREFIX + f"{left} — {right}"
    return BULLET_PREFIX + f"{left} / {right}"


def parse_changelog(text: str) -> list[Version]:
    """按 CHANGELOG 出现顺序（新版本在前）解析出版本及其要点。"""
    versions: list[Version] = []
    current: Version | None = None
    for raw in text.splitlines():
        heading = HEADING_RE.match(raw.strip())
        if heading:
            current = Version(version=heading.group(1), date=heading.group(2) or "")
            versions.append(current)
            continue
        if raw.startswith("## "):  # 其他二级标题（如「未发布」）结束当前版本
            current = None
            continue
        if current is None:
            continue
        match = ITEM_RE.match(raw.strip())
        if match:
            current.bullets.append(format_bullet(match.group(1)))
    return [v for v in versions if v.bullets]


# --------------------------------------------------------------------------- docx


def _fill_cell(cell, lines: list[str]) -> None:
    """用 lines 重写单元格，同时保留首段的字体/字号/段落格式。"""
    template = copy.deepcopy(cell.paragraphs[0]._p)
    for paragraph in list(cell.paragraphs):
        paragraph._p.getparent().remove(paragraph._p)
    for _ in lines:
        cell._tc.append(copy.deepcopy(template))
    for paragraph, line in zip(cell.paragraphs, lines):
        runs = paragraph.runs
        if runs:
            runs[0].text = line
            for extra in runs[1:]:
                extra._r.getparent().remove(extra._r)
        else:
            paragraph.add_run(line)


def _find_table(doc):
    for table in doc.tables:
        header = " ".join(cell.text for cell in table.rows[0].cells)
        if "版本" in header and len(table.columns) >= 3:
            return table
    return None


def _row_version(row) -> str | None:
    match = re.match(r"^\s*v?(\d+\.\d+\.\d+)\s*$", row.cells[0].text)
    return match.group(1) if match else None


def _insert_row_before(table, index: int, source_row, values: tuple[str, str, list[str]]):
    """复制 source_row 的格式造一行新行，插到 index 位置后填充内容。"""
    new_tr = copy.deepcopy(source_row._tr)
    if index >= len(table.rows):  # 插到表尾
        table._tbl.append(new_tr)
        row = table.rows[-1]
    else:
        table.rows[index]._tr.addprevious(new_tr)
        row = table.rows[index]
    _fill_cell(row.cells[0], [values[0]])
    _fill_cell(row.cells[1], [values[1]])
    _fill_cell(row.cells[2], values[2])
    return row


def sync(docx_path: Path, changelog_path: Path, *, force: bool, dry_run: bool) -> dict:
    from docx import Document

    versions = parse_changelog(changelog_path.read_text(encoding="utf-8"))
    if not versions:
        raise SystemExit(f"没从 {changelog_path} 解析到任何版本，检查标题格式是否为 `## v0.3.0 — 2026-12-08`")

    doc = Document(str(docx_path))
    table = _find_table(doc)
    if table is None:
        raise SystemExit(f"{docx_path} 里找不到「版本 / 日期 / 主要更新」三列表格")

    existing = {_row_version(row): row for row in table.rows[1:] if _row_version(row)}
    report = {"added": [], "updated": [], "kept": [], "orphan": []}

    for version in sorted(versions, key=lambda v: v.key, reverse=True):
        row = existing.get(version.version)
        values = (
            f"v{version.version}",
            version.date or (row.cells[1].text if row else ""),
            version.bullets,
        )
        if row is None:
            if dry_run:
                report["added"].append(version.version)
                continue
            # 找到第一条版本号更小的行，插在它前面；都比它大就追加到表尾
            target = len(table.rows)
            for index in range(1, len(table.rows)):
                found = _row_version(table.rows[index])
                if found and tuple(int(x) for x in found.split(".")) < version.key:
                    target = index
                    break
            source = table.rows[1] if len(table.rows) > 1 else None
            if source is None:
                raise SystemExit("表格只有表头，没有可作格式模板的数据行")
            _insert_row_before(table, target, source, values)
            report["added"].append(version.version)
        elif force and [p.text for p in row.cells[2].paragraphs] != version.bullets:
            if dry_run:
                report["updated"].append(version.version)
                continue
            _fill_cell(row.cells[2], version.bullets)
            row.cells[1].text = values[1]
            report["updated"].append(version.version)
        else:
            report["kept"].append(version.version)

    known = {v.version for v in versions}
    report["orphan"] = [v for v in existing if v not in known]

    if not dry_run and (report["added"] or report["updated"]):
        doc.save(str(docx_path))
    return report


# --------------------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把 CHANGELOG.md 同步到更新日志 docx")
    parser.add_argument("--changelog", type=Path, default=DEFAULT_CHANGELOG)
    parser.add_argument("--docx", type=Path, default=DEFAULT_DOCX)
    parser.add_argument("--check", action="store_true", help="只检查滞后，滞后返回 1")
    parser.add_argument("--dry-run", action="store_true", help="只报告，不写文件")
    parser.add_argument("--force", action="store_true", help="连已有版本行一并重写")
    args = parser.parse_args(argv)

    for path, hint in ((args.changelog, "CHANGELOG"), (args.docx, "更新日志 docx")):
        if not path.exists():
            print(f"✗ 找不到{hint}：{path}")
            return 2

    try:
        report = sync(args.docx, args.changelog, force=args.force, dry_run=args.dry_run or args.check)
    except SystemExit as exc:
        print(f"✗ {exc}")
        return 2
    except Exception as exc:  # 钩子里不要抛栈，给一行可读的原因
        print(f"✗ 同步失败：{type(exc).__name__}: {exc}")
        return 2

    added, updated, orphan = report["added"], report["updated"], report["orphan"]
    if added:
        print(f"{'将新增' if (args.dry_run or args.check) else '已新增'}：" + "、".join(f"v{v}" for v in added))
    if updated:
        print(f"{'将重写' if (args.dry_run or args.check) else '已重写'}：" + "、".join(f"v{v}" for v in updated))
    if orphan:
        print("提示：docx 里有 CHANGELOG 未记录的版本（未改动）：" + "、".join(f"v{v}" for v in orphan))
    if not added and not updated:
        print(f"✓ 已是最新（{len(report['kept'])} 个版本一致）")

    if args.check and (added or updated):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
