"""CHANGELOG → docx 同步脚本的测试。

纯函数（解析、切分、要点格式化）用字符串直接测；docx 相关用例在临时文档上跑，
不碰桌面那份真文件。python-docx 是开发依赖，CI 未装时整组跳过。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import changelog_sync as cs


SAMPLE = """# Changelog · 更新日志

## v0.3.0 — 2026-12-08

- **Personal prompt library / 个人提示词库** — A new Favorites view: save prompts and rate them. 新增收藏视图：把提示词存进来并评分。
- **Tests / 测试** — 123 passing, up from 84. 123 项通过（原 84 项）。

## v0.2.1 — 2026-12-08

- **Breakdown cache / 拆解缓存** — Repeated script returns the cached result. 相同剧本命中缓存。

## v0.1.0

- 首发版本，仅中文说明。
"""


# --------------------------------------------------------------------- 纯函数


def test_parse_reads_versions_in_file_order():
    versions = cs.parse_changelog(SAMPLE)
    assert [v.version for v in versions] == ["0.3.0", "0.2.1", "0.1.0"]


def test_parse_reads_date_and_skips_it_when_absent():
    versions = {v.version: v for v in cs.parse_changelog(SAMPLE)}
    assert versions["0.3.0"].date == "2026-12-08"
    assert versions["0.1.0"].date == ""


def test_parse_collects_one_bullet_per_item():
    versions = {v.version: v for v in cs.parse_changelog(SAMPLE)}
    assert len(versions["0.3.0"].bullets) == 2
    assert len(versions["0.1.0"].bullets) == 1


def test_version_key_sorts_numerically_not_lexically():
    assert cs.Version("0.10.0").key > cs.Version("0.9.0").key
    assert cs.Version("0.3.0").key > cs.Version("0.2.9").key


def test_bullet_puts_chinese_first_then_english():
    line = "**Personal prompt library / 个人提示词库** — A new Favorites view. 新增收藏视图。"
    assert cs.format_bullet(line) == "• 个人提示词库：新增收藏视图。 / Personal prompt library: A new Favorites view."


def test_bullet_without_english_half_has_no_dangling_separator():
    bullet = cs.format_bullet("首发版本，仅中文说明。")
    assert bullet == "• 首发版本，仅中文说明。"
    assert not bullet.rstrip().endswith("/")


def test_bullet_strips_bold_markers():
    assert "**" not in cs.format_bullet("**Windows 支持**：`run.cmd` 一键启动。")


def test_bullet_keeps_english_only_items_readable():
    bullet = cs.format_bullet("**Demo mode** — Works offline without a key.")
    assert "Works offline without a key." in bullet
    assert "• " in bullet


# --------------------------------------------------------------------- 文档同步


docx = pytest.importorskip("docx", reason="python-docx 是开发依赖，未安装时跳过")


@pytest.fixture()
def docx_path(tmp_path):
    """造一份与真文档同构的最小文件：标题、三列表格、一行 v0.2.1。"""
    from docx import Document

    doc = Document()
    doc.add_paragraph("Prompt Assistant · 更新日志 / Changelog")
    table = doc.add_table(rows=2, cols=3)
    for cell, text in zip(table.rows[0].cells, ("版本 / Version", "日期 / Date", "主要更新 / Highlights")):
        cell.text = text
    for cell, text in zip(table.rows[1].cells, ("v0.2.1", "2026-12-08", "• 旧条目")):
        cell.text = text
    path = tmp_path / "log.docx"
    doc.save(str(path))
    return path


def test_sync_inserts_missing_version_at_the_top(docx_path, tmp_path):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE, encoding="utf-8")

    report = cs.sync(docx_path, changelog, force=False, dry_run=False)

    assert "0.3.0" in report["added"]
    from docx import Document

    rows = Document(str(docx_path)).tables[0].rows
    assert [r.cells[0].text for r in rows] == ["版本 / Version", "v0.3.0", "v0.2.1", "v0.1.0"]


def test_sync_is_idempotent(docx_path, tmp_path):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE, encoding="utf-8")

    cs.sync(docx_path, changelog, force=False, dry_run=False)
    second = cs.sync(docx_path, changelog, force=False, dry_run=False)

    assert second["added"] == []
    assert "0.3.0" in second["kept"]


def test_check_mode_reports_without_writing(docx_path, tmp_path):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE, encoding="utf-8")
    before = docx_path.read_bytes()

    report = cs.sync(docx_path, changelog, force=False, dry_run=True)

    assert "0.3.0" in report["added"]
    assert docx_path.read_bytes() == before


def test_existing_rows_are_left_alone_unless_forced(docx_path, tmp_path):
    from docx import Document

    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE, encoding="utf-8")

    def highlights_of(version: str) -> str:
        for row in Document(str(docx_path)).tables[0].rows[1:]:
            if row.cells[0].text == version:
                return row.cells[2].text
        raise AssertionError(f"找不到 {version} 行")

    cs.sync(docx_path, changelog, force=False, dry_run=False)
    assert highlights_of("v0.2.1") == "• 旧条目"

    cs.sync(docx_path, changelog, force=True, dry_run=False)
    assert "拆解缓存" in highlights_of("v0.2.1")


def test_orphan_versions_are_reported_not_deleted(docx_path, tmp_path):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE, encoding="utf-8")

    report = cs.sync(docx_path, changelog, force=False, dry_run=False)

    # v0.2.1 在 CHANGELOG 中有、v0.1.0 没有；文档里只存在 v0.2.1，故不应有孤儿行
    assert report["orphan"] == []


# ------------------------------------------------------------------ 产物位置与镜像


def test_default_target_lives_inside_the_repo():
    """产物必须落在仓库内，才能被版本管理——不能再写回桌面。"""
    assert cs.DEFAULT_DOCX == cs.ROOT / "docs" / "changelog.docx"


def test_init_builds_document_with_every_version(tmp_path):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE, encoding="utf-8")
    target = tmp_path / "new" / "changelog.docx"

    code = cs.main(["--changelog", str(changelog), "--docx", str(target), "--init", "--no-mirror"])

    assert code == 0
    from docx import Document

    doc = Document(str(target))
    rows = doc.tables[0].rows
    assert [r.cells[0].text for r in rows] == ["版本 / Version", "v0.3.0", "v0.2.1", "v0.1.0"]


def test_main_mirrors_into_existing_copy(tmp_path):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE, encoding="utf-8")
    source = tmp_path / "changelog.docx"
    mirror = tmp_path / "desktop-copy.docx"
    cs.init_docx(source)
    cs.init_docx(mirror)

    code = cs.main(["--changelog", str(changelog), "--docx", str(source), "--mirror", str(mirror)])

    assert code == 0
    from docx import Document

    assert len(Document(str(mirror)).tables[0].rows) == len(Document(str(source)).tables[0].rows)


def test_missing_mirror_is_not_created(tmp_path):
    """桌面副本被删掉后，同步不该凭空把它造回来。"""
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(SAMPLE, encoding="utf-8")
    source = tmp_path / "changelog.docx"
    cs.init_docx(source)
    absent = tmp_path / "gone.docx"

    cs.main(["--changelog", str(changelog), "--docx", str(source), "--mirror", str(absent)])

    assert not absent.exists()
