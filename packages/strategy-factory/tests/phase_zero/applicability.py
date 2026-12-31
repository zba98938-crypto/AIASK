"""Material scope for the offline P0 baseline only."""

import hashlib
import json

REASONS = {
    "schema-before.json": "P0 仅运行隔离基线，未发起业务库迁移，无迁移前快照。",
    "schema-after.json": "P0 未执行迁移，无迁移后结构可比对。",
    "object-lineage.jsonl": "P0 使用合成夹具，无生产业务对象写入或生产谱系。",
    "rollback-rehearsal.md": "P0 未部署或切换业务版本，临时库关闭和导出清理由基线脚本负责。",
}
LEGACY = "schema、生产对象谱系及生产回滚演练不适用，本阶段无业务写入或迁移。"


def declarations():
    return {
        name: {"status": "not_applicable", "reason": reason}
        for name, reason in REASONS.items()
    }


def reviewed_scope(pack):
    try:
        data = json.loads((pack / "manifest.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return set()
    if (
        not isinstance(data, dict)
        or data.get("phase") != "P0"
        or data.get("gate") != "blocked"
    ):
        return set()
    files = data.get("files")
    if not isinstance(files, dict):
        return set()
    for name in ("reviewer-signoff.md", "issue-matrix.csv"):
        path = pack / name
        if not path.is_file() or hashlib.sha256(
            path.read_bytes()
        ).hexdigest() != files.get(name):
            return set()
    review = (pack / "reviewer-signoff.md").read_text(encoding="utf-8")
    if LEGACY not in review:
        return set()
    if "applicability" not in data:
        return set(REASONS) - files.keys()
    items = data["applicability"]
    if not isinstance(items, dict):
        return set()
    return {
        name
        for name, record in declarations().items()
        if name not in files and items.get(name) == record
    }
