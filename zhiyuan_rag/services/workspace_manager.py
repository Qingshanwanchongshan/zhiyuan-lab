"""Multi-workspace registry, scenario templates, workspace instructions, and folder sync."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
from uuid import uuid4
import zipfile

from .workspace_backup import export_workspace, restore_workspace

SUPPORTED_SYNC_EXTENSIONS = frozenset({
    ".pdf", ".docx", ".md", ".markdown", ".txt",
    ".png", ".jpg", ".jpeg", ".webp", ".bmp",
})
IGNORED_DIR_NAMES = frozenset({
    ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__", ".idea", ".vscode",
})


@dataclass(frozen=True)
class WorkspaceTemplate:
    id: str
    name: str
    tagline: str
    accent: str
    default_instructions: str
    checklist_categories: tuple[str, ...]
    scoring_fields: dict[str, tuple[str, ...]]
    sample_prompts: tuple[str, ...]


WORKSPACE_TEMPLATES: dict[str, WorkspaceTemplate] = {
    "general": WorkspaceTemplate(
        id="general",
        name="通用知识库",
        tagline="适合团队文档问答、知识图谱、版本比对与长期笔记沉淀",
        accent="#6043b5",
        default_instructions="",
        checklist_categories=("条件", "材料", "步骤", "截止日期"),
        scoring_fields={
            "项目名称": ("项目名称", "事项名称", "名称", "条目"),
            "类别": ("类别", "级别", "类型", "分类"),
            "档次": ("档次", "等级", "奖项", "标准"),
            "日期": ("日期", "时间", "生效日期"),
            "人数": ("人数", "规模", "数量"),
            "排序": ("排序", "排名", "位次"),
        },
        sample_prompts=(
            "总结当前工作区核心文档的关键结论，并列出主要争议或待确认事项。",
            "对比最近更新的文档版本差异。",
        ),
    ),
    "campus": WorkspaceTemplate(
        id="campus",
        name="校园事务与综测（示例模板）",
        tagline="内置高校奖学金/申报清单核查与获奖证书加分核算工作流",
        accent="#176451",
        default_instructions=(
            "优先严格核对校园通知中的申报条件、必备材料、办理步骤、截止时间和加分条款。"
            "若制度未明确说明折算或累加规则，请明确提示需人工复核。"
        ),
        checklist_categories=("条件", "材料", "步骤", "截止日期"),
        scoring_fields={
            "赛事名称": ("赛事名称", "竞赛名称", "赛事", "竞赛", "比赛名称", "适用赛事"),
            "赛事级别": ("赛事级别", "竞赛级别", "级别", "赛事层级", "竞赛层级"),
            "奖项": ("奖项", "获奖等级", "奖项等级", "获奖等次", "等次"),
            "日期": ("日期", "获奖日期", "颁发日期"),
            "团队人数": ("团队人数", "成员人数", "团队规模"),
            "个人排名": ("个人排名", "团队排名", "成员排名", "个人名次"),
        },
        sample_prompts=(
            "对比报名通知最近两个版本，再查看清单完成进度。",
            "根据竞赛加分制度，校级一等奖、3人团队第2名能加多少分？",
        ),
    ),
    "research": WorkspaceTemplate(
        id="research",
        name="科研与课题组",
        tagline="面向文献精读、基金申报核查、实验数据表格统计与组会纪要管理",
        accent="#2563eb",
        default_instructions=(
            "回答科研与实验问题时，优先核对指标定义、样本量、对比基线、数据集版本与时间范围。"
            "严禁外推未在文献或实验记录表中出现的数值结论。"
        ),
        checklist_categories=("申报条件", "提交材料", "实验与伦理步骤", "截稿节点"),
        scoring_fields={
            "成果名称": ("成果名称", "论文名称", "专利名称", "项目名称"),
            "分区/级别": ("分区", "级别", "会议级别", "期刊分区", "类别"),
            "录用/奖项": ("录用状态", "奖项", "等级", "成果类型"),
            "日期": ("发表日期", "日期", "录用日期"),
            "作者人数": ("作者人数", "团队人数", "人数"),
            "作者顺位": ("作者顺位", "个人排名", "位次", "排名"),
        },
        sample_prompts=(
            "统计实验记录表中各方法的核心指标对比并找出最高项。",
            "整理当前课题组基金申报材料的必备清单与时间节点。",
        ),
    ),
    "project_compliance": WorkspaceTemplate(
        id="project_compliance",
        name="项目合规与标书审查",
        tagline="适用于招投标废标红线核查、企业制度冲突审计、合同条款与报销核算",
        accent="#b45309",
        default_instructions=(
            "严格逐字核对金额、税率、比例、日期、违约责任与强制性准入条款，"
            "明确区分强制性要求（必须/不得/废标）与建议性条款。"
        ),
        checklist_categories=("资质要求", "必备材料", "响应与审批流程", "红线与时限"),
        scoring_fields={
            "事项/单据": ("事项名称", "单据类型", "费用类型", "项目名称"),
            "城市/级别": ("城市级别", "岗位级别", "级别", "类别"),
            "标准/档次": ("标准", "档次", "等级", "奖项"),
            "日期": ("日期", "发生日期", "开票日期"),
            "人数/天数": ("人数", "天数", "数量", "团队人数"),
            "分摊/顺位": ("分摊比例", "顺位", "个人排名", "排名"),
        },
        sample_prompts=(
            "检查两版制度文档在审批权限、金额上限和截止时间上有哪些冲突？",
            "提取招标文件中的全部废标红线与必须盖章材料清单。",
        ),
    ),
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_template(template_id: str | None) -> WorkspaceTemplate:
    return WORKSPACE_TEMPLATES.get(template_id or "general", WORKSPACE_TEMPLATES["general"])


@dataclass
class WorkspaceProfile:
    id: str
    name: str
    db_path: str
    template: str = "general"
    description: str = ""
    accent: str = ""
    instructions: str = ""
    glossary: dict[str, str] = field(default_factory=dict)
    sync_folders: list[str] = field(default_factory=list)
    team_binding: dict | None = None
    web_scope: dict | None = None
    custom_categories: list[str] = field(default_factory=list)
    pinned: bool = False
    created_at: str = ""
    last_opened_at: str = ""

    def __post_init__(self):
        tpl = get_template(self.template)
        self.template = tpl.id
        if not self.accent:
            self.accent = tpl.accent
        if not self.created_at:
            self.created_at = _utc_now()
        if not self.last_opened_at:
            self.last_opened_at = self.created_at

    @property
    def checklist_categories(self) -> tuple[str, ...]:
        cleaned = tuple(item.strip() for item in self.custom_categories if isinstance(item, str) and item.strip())
        return cleaned or get_template(self.template).checklist_categories

    def effective_instructions(self, pinned_memories: list[dict] | None = None) -> str:
        parts: list[str] = []
        tpl = get_template(self.template)
        if tpl.default_instructions:
            parts.append(f"场景规范（{tpl.name}）：{tpl.default_instructions}")
        if self.instructions.strip():
            parts.append(f"项目自定义指令：\n{self.instructions.strip()}")
        if self.glossary:
            lines = [f"- {k}：{v}" for k, v in self.glossary.items() if str(k).strip() and str(v).strip()]
            if lines:
                parts.append("项目术语词典：\n" + "\n".join(lines[:30]))
        if pinned_memories:
            mem_lines = [
                f"- [{m.get('kind', 'note')}] {m.get('title', '')}：{str(m.get('content', ''))[:240]}"
                for m in pinned_memories[:8]
            ]
            if mem_lines:
                parts.append("已置顶的工作区长期记忆（人工确认）：\n" + "\n".join(mem_lines))
        return "\n\n".join(parts)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "WorkspaceProfile":
        known = {
            "id", "name", "db_path", "template", "description", "accent",
            "instructions", "glossary", "sync_folders", "team_binding",
            "web_scope", "custom_categories", "pinned", "created_at", "last_opened_at",
        }
        payload = {k: v for k, v in data.items() if k in known}
        return cls(**payload)


class WorkspaceManager:
    """Persists and orchestrates multiple isolated project/team workspaces."""

    def __init__(self, registry_dir: str | Path, default_db_path: str | Path | None = None):
        self.registry_dir = Path(registry_dir).expanduser().resolve()
        self.registry_dir.mkdir(parents=True, exist_ok=True)
        self.registry_path = self.registry_dir / "workspaces.json"
        self.workspaces_root = self.registry_dir / "workspaces"
        self.workspaces_root.mkdir(parents=True, exist_ok=True)
        self._workspaces: dict[str, WorkspaceProfile] = {}
        self._active_id: str | None = None
        self._load()
        if default_db_path is not None:
            self.ensure_registered(Path(default_db_path), make_active=self._active_id is None)
        elif not self._workspaces:
            created = self.create_workspace(
                "默认工作区",
                template="campus",
                description="默认本地知识库工作区（内置校园事务示例模板，可随时新建或切换工作区）",
            )
            self._active_id = created.id
            self._save()

    def _load(self) -> None:
        if not self.registry_path.is_file():
            return
        try:
            raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        items = raw.get("workspaces", [])
        if isinstance(items, list):
            for entry in items:
                if isinstance(entry, dict) and entry.get("id") and entry.get("db_path"):
                    profile = WorkspaceProfile.from_dict(entry)
                    self._workspaces[profile.id] = profile
        active = raw.get("active_id")
        if isinstance(active, str) and active in self._workspaces:
            self._active_id = active

    def _save(self) -> None:
        payload = {
            "version": 1,
            "active_id": self._active_id,
            "workspaces": [profile.to_dict() for profile in self._workspaces.values()],
        }
        tmp = self.registry_path.with_name(f"workspaces.{uuid4().hex}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.registry_path)

    def ensure_registered(
        self, db_path: str | Path, *, name: str | None = None, template: str = "campus", make_active: bool = False,
    ) -> WorkspaceProfile:
        resolved = str(Path(db_path).expanduser().resolve())
        for profile in self._workspaces.values():
            if str(Path(profile.db_path).expanduser().resolve()) == resolved:
                if make_active:
                    self._active_id = profile.id
                    profile.last_opened_at = _utc_now()
                    self._save()
                return profile
        ws_id = "default" if "default" not in self._workspaces else uuid4().hex[:12]
        title = name or ("默认工作区" if ws_id == "default" else Path(resolved).stem)
        profile = WorkspaceProfile(
            id=ws_id,
            name=title,
            db_path=resolved,
            template=template,
            description="本地工作区" if ws_id != "default" else "默认本地知识库工作区",
        )
        self._workspaces[profile.id] = profile
        if make_active or self._active_id is None:
            self._active_id = profile.id
        self._save()
        return profile

    @property
    def active(self) -> WorkspaceProfile:
        if self._active_id and self._active_id in self._workspaces:
            return self._workspaces[self._active_id]
        first = next(iter(self._workspaces.values()))
        self._active_id = first.id
        self._save()
        return first

    def get(self, ws_id: str) -> WorkspaceProfile:
        if ws_id not in self._workspaces:
            raise KeyError(f"工作区不存在：{ws_id}")
        return self._workspaces[ws_id]

    def list_workspaces(self) -> list[WorkspaceProfile]:
        return sorted(
            self._workspaces.values(),
            key=lambda p: (1 if p.pinned else 0, p.last_opened_at, p.created_at),
            reverse=True,
        )

    def create_workspace(
        self,
        name: str,
        *,
        template: str = "general",
        description: str = "",
        accent: str = "",
        instructions: str = "",
        glossary: dict[str, str] | None = None,
        sync_folders: list[str] | tuple[str, ...] = (),
        team_binding: dict | None = None,
        custom_categories: list[str] | tuple[str, ...] = (),
        db_path: str | Path | None = None,
        pinned: bool = False,
    ) -> WorkspaceProfile:
        clean_name = name.strip()
        if not clean_name or len(clean_name) > 80:
            raise ValueError("工作区名称长度须在 1 到 80 个字符之间")
        ws_id = uuid4().hex[:12]
        if db_path is None:
            ws_dir = self.workspaces_root / ws_id
            ws_dir.mkdir(parents=True, exist_ok=True)
            resolved_db = ws_dir / "workspace.sqlite3"
        else:
            resolved_db = Path(db_path).expanduser().resolve()
            resolved_db.parent.mkdir(parents=True, exist_ok=True)
        tpl = get_template(template)
        profile = WorkspaceProfile(
            id=ws_id,
            name=clean_name,
            db_path=str(resolved_db),
            template=tpl.id,
            description=description.strip(),
            accent=accent or tpl.accent,
            instructions=instructions.strip(),
            glossary={str(k).strip(): str(v).strip() for k, v in (glossary or {}).items() if str(k).strip()},
            sync_folders=[str(Path(f).expanduser().resolve()) for f in sync_folders if str(f).strip()],
            team_binding=dict(team_binding) if team_binding else None,
            custom_categories=[c.strip() for c in custom_categories if str(c).strip()],
            pinned=bool(pinned),
        )
        self._workspaces[profile.id] = profile
        self._save()
        return profile

    def update_workspace(self, ws_id: str, **updates) -> WorkspaceProfile:
        profile = self.get(ws_id)
        if "name" in updates:
            clean = str(updates["name"]).strip()
            if not clean or len(clean) > 80:
                raise ValueError("工作区名称长度须在 1 到 80 个字符之间")
            profile.name = clean
        if "description" in updates:
            profile.description = str(updates["description"]).strip()
        if "template" in updates:
            profile.template = get_template(updates["template"]).id
        if "accent" in updates and updates["accent"]:
            profile.accent = str(updates["accent"]).strip()
        if "instructions" in updates:
            profile.instructions = str(updates["instructions"]).strip()
        if "glossary" in updates and isinstance(updates["glossary"], dict):
            profile.glossary = {
                str(k).strip(): str(v).strip()
                for k, v in updates["glossary"].items()
                if str(k).strip() and str(v).strip()
            }
        if "sync_folders" in updates:
            folders = []
            for folder in updates["sync_folders"] or ():
                text = str(folder).strip()
                if text:
                    resolved = str(Path(text).expanduser().resolve())
                    if resolved not in folders:
                        folders.append(resolved)
            profile.sync_folders = folders
        if "team_binding" in updates:
            profile.team_binding = dict(updates["team_binding"]) if updates["team_binding"] else None
        if "web_scope" in updates:
            profile.web_scope = dict(updates["web_scope"]) if updates["web_scope"] else None
        if "custom_categories" in updates:
            profile.custom_categories = [
                str(c).strip() for c in (updates["custom_categories"] or ()) if str(c).strip()
            ]
        if "pinned" in updates:
            profile.pinned = bool(updates["pinned"])
        self._save()
        return profile

    def activate(self, ws_id: str) -> WorkspaceProfile:
        profile = self.get(ws_id)
        self._active_id = profile.id
        profile.last_opened_at = _utc_now()
        self._save()
        return profile

    def delete_workspace(self, ws_id: str, *, delete_files: bool = False) -> WorkspaceProfile:
        if len(self._workspaces) <= 1:
            raise ValueError("至少需要保留一个工作区")
        profile = self.get(ws_id)
        del self._workspaces[ws_id]
        if self._active_id == ws_id:
            self._active_id = self.list_workspaces()[0].id
        self._save()
        if delete_files:
            db_file = Path(profile.db_path)
            ws_dir = db_file.parent
            if ws_dir.resolve().is_relative_to(self.workspaces_root.resolve()):
                shutil.rmtree(ws_dir, ignore_errors=True)
            else:
                for suffix in ("", "-wal", "-shm"):
                    Path(str(db_file) + suffix).unlink(missing_ok=True)
        return self.active

    def export_package(self, ws_id: str, workspace_store, target_path: str | Path) -> str:
        """Export a portable .zyws package containing DB, attachments, and WorkspaceProfile."""
        profile = self.get(ws_id)
        target = Path(target_path)
        exported = Path(export_workspace(workspace_store, target))
        with zipfile.ZipFile(exported, "a", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(
                "workspace_profile.json",
                json.dumps(profile.to_dict(), ensure_ascii=False, indent=2),
            )
        return str(exported)

    def import_package(self, archive_path: str | Path, *, name: str | None = None) -> WorkspaceProfile:
        """Import a .zyws or workspace backup ZIP as a new isolated workspace."""
        archive = Path(archive_path)
        ws_id = uuid4().hex[:12]
        destination = self.workspaces_root / ws_id
        db_file = restore_workspace(archive, destination)
        meta: dict = {}
        with zipfile.ZipFile(archive) as zf:
            if "workspace_profile.json" in zf.namelist():
                try:
                    meta = json.loads(zf.read("workspace_profile.json").decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    meta = {}
        profile = WorkspaceProfile(
            id=ws_id,
            name=(name or meta.get("name") or archive.stem).strip()[:80],
            db_path=str(Path(db_file).resolve()),
            template=meta.get("template", "general"),
            description=meta.get("description", f"从 {archive.name} 导入的工作区"),
            accent=meta.get("accent", ""),
            instructions=meta.get("instructions", ""),
            glossary=meta.get("glossary") if isinstance(meta.get("glossary"), dict) else {},
            custom_categories=meta.get("custom_categories") if isinstance(meta.get("custom_categories"), list) else [],
        )
        self._workspaces[profile.id] = profile
        self._save()
        return profile

    def sync_workspace_folders(self, ws_id: str, service, cancelled=None, progress=None) -> dict:
        """Scan mounted folders and incrementally ingest/update supported files."""
        profile = self.get(ws_id)
        counts = {"scanned": 0, "imported": 0, "replaced": 0, "duplicate": 0, "failed": 0, "details": []}
        files: list[Path] = []
        for folder_str in profile.sync_folders:
            folder = Path(folder_str)
            if not folder.is_dir():
                counts["failed"] += 1
                counts["details"].append(f"跳过不可用目录：{folder_str}")
                continue
            for path in sorted(folder.rglob("*")):
                if any(part in IGNORED_DIR_NAMES or part.startswith(".") for part in path.relative_to(folder).parts):
                    continue
                if path.is_file() and path.suffix.lower() in SUPPORTED_SYNC_EXTENSIONS:
                    files.append(path)
        counts["scanned"] = len(files)
        for index, file_path in enumerate(files, 1):
            if cancelled is not None and cancelled.is_set():
                break
            if progress is not None:
                progress(f"正在同步文件夹 ({index}/{len(files)})：{file_path.name}")
            try:
                result = service.add_document(file_path)
            except Exception as exc:
                counts["failed"] += 1
                counts["details"].append(f"失败 · {file_path.name}：{exc}")
            else:
                counts[result.status] = counts.get(result.status, 0) + 1
                if result.status != "duplicate":
                    counts["details"].append(f"{result.status} · {file_path.name}")
        return counts
