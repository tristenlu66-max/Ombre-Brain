# ============================================================
# Module: Memory Bucket Manager (bucket_manager.py)
# 模块：记忆桶管理器
#
# CRUD operations, multi-dimensional index search, activation updates
# for memory buckets.
# 记忆桶的增删改查、多维索引搜索、激活更新。
#
# Core design:
# 核心逻辑：
#   - Each bucket = one Markdown file (YAML frontmatter + body)
#     每个记忆桶 = 一个 Markdown 文件
#   - Storage by type: permanent / dynamic / archive
#     存储按类型分目录
#   - Multi-dimensional soft index: domain + valence/arousal + fuzzy text
#     多维软索引：主题域 + 情感坐标 + 文本模糊匹配
#   - Search strategy: domain pre-filter → weighted multi-dim ranking
#     搜索策略：主题域预筛 → 多维加权精排
#   - Emotion coordinates based on Russell circumplex model:
#     情感坐标基于环形情感模型（Russell circumplex）：
#       valence (0~1): 0=negative → 1=positive
#       arousal (0~1): 0=calm → 1=excited
#
# Depended on by: server.py, decay_engine.py
# 被谁依赖：server.py, decay_engine.py
# ============================================================

import copy
import os
import math
import logging
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional

import frontmatter
from rapidfuzz import fuzz

from utils import generate_bucket_id, sanitize_name, clean_display_name, safe_path, now_iso

logger = logging.getLogger("ombre_brain.bucket")

# 搜索时归档桶照样能出，排名打个八折，让活着的桶先
ARCHIVED_RANK_FACTOR = 0.8


class BucketManager:
    """
    Memory bucket manager — entry point for all bucket CRUD operations.
    Buckets are stored as Markdown files with YAML frontmatter for metadata
    and body for content. Natively compatible with Obsidian browsing/editing.
    记忆桶管理器 —— 所有桶的 CRUD 操作入口。
    桶以 Markdown 文件存储，YAML frontmatter 存元数据，正文存内容。
    天然兼容 Obsidian 直接浏览和编辑。
    """

    def __init__(self, config: dict, embedding_engine=None):
        # --- Read storage paths from config / 从配置中读取存储路径 ---
        self.base_dir = config["buckets_dir"]
        self.permanent_dir = os.path.join(self.base_dir, "permanent")
        self.dynamic_dir = os.path.join(self.base_dir, "dynamic")
        self.archive_dir = os.path.join(self.base_dir, "archive")
        self.feel_dir = os.path.join(self.base_dir, "feel")
        self.note_dir = os.path.join(self.base_dir, "note")  # Tristen's companion notes / 鸿湍的笔记
        self.self_dir = os.path.join(self.base_dir, "self")  # AI self-cognition (I tool) / 自我认知桶
        # 海沟 (2027-01-02)：list_all / get / _find_bucket_file 默认都不进这个目录，
        # 所以浮现、检索、做梦、漫步、衰减全都碰不到。里面照原样保留
        # 「类型/主题」的路径，捞回来时原路放回。
        self.trench_dir = os.path.join(self.base_dir, "trench")
        # path -> ((mtime_ns, size), metadata, content), see _load_bucket
        # 解析缓存：桶文件没改过就不重复解析
        self._parse_cache: dict[str, tuple] = {}
        self.fuzzy_threshold = config.get("matching", {}).get("fuzzy_threshold", 50)
        self.max_results = config.get("matching", {}).get("max_results", 5)

        # --- Wikilink config / 双链配置 ---
        wikilink_cfg = config.get("wikilink", {})
        self.wikilink_enabled = wikilink_cfg.get("enabled", True)
        self.wikilink_use_tags = wikilink_cfg.get("use_tags", False)
        self.wikilink_use_domain = wikilink_cfg.get("use_domain", True)
        self.wikilink_use_auto_keywords = wikilink_cfg.get("use_auto_keywords", True)
        self.wikilink_auto_top_k = wikilink_cfg.get("auto_top_k", 8)
        self.wikilink_min_len = wikilink_cfg.get("min_keyword_len", 2)
        self.wikilink_exclude_keywords = set(wikilink_cfg.get("exclude_keywords", []))
        self.wikilink_stopwords = {
            "的", "了", "在", "是", "我", "有", "和", "就", "不", "人",
            "都", "一个", "上", "也", "很", "到", "说", "要", "去",
            "你", "会", "着", "没有", "看", "好", "自己", "这", "他", "她",
            "我们", "你们", "他们", "然后", "今天", "昨天", "明天", "一下",
            "the", "and", "for", "are", "but", "not", "you", "all", "can",
            "had", "her", "was", "one", "our", "out", "has", "have", "with",
            "this", "that", "from", "they", "been", "said", "will", "each",
        }
        self.wikilink_stopwords |= {w.lower() for w in self.wikilink_exclude_keywords}

        # --- Search scoring weights / 检索权重配置 ---
        scoring = config.get("scoring_weights", {})
        self.w_topic = scoring.get("topic_relevance", 4.0)
        self.w_emotion = scoring.get("emotion_resonance", 2.0)
        self.w_time = scoring.get("time_proximity", 1.5)
        self.w_importance = scoring.get("importance", 1.0)
        self.content_weight = scoring.get("content_weight", 1.0)  # body×1, per spec

        # --- Optional embedding engine for pre-filtering / 可选 embedding 引擎，用于预筛候选集 ---
        self.embedding_engine = embedding_engine

    # ---------------------------------------------------------
    # Create a new bucket
    # 创建新桶
    # Write content and metadata into a .md file
    # 将内容和元数据写入一个 .md 文件
    # ---------------------------------------------------------
    async def create(
        self,
        content: str,
        tags: list[str] = None,
        importance: int = 5,
        domain: list[str] = None,
        valence: float = 0.5,
        arousal: float = 0.3,
        bucket_type: str = "dynamic",
        name: str = None,
        pinned: bool = False,
        protected: bool = False,
        links: list[dict] = None,
    ) -> str:
        """
        Create a new memory bucket, return bucket ID.
        创建一个新的记忆桶，返回桶 ID。

        pinned/protected=True: bucket won't be merged, decayed, or have importance changed.
        Importance is locked to 10 for pinned/protected buckets.
        pinned/protected 桶不参与合并与衰减，importance 强制锁定为 10。
        """
        bucket_id = generate_bucket_id()
        # 标题保留斜杠；文件名在下面另外清洗
        bucket_name = clean_display_name(name) if name else bucket_id
        # feel buckets are allowed to have empty domain; others default to ["未分类"]
        if bucket_type == "feel":
            domain = domain if domain is not None else []
        elif bucket_type == "note":
            domain = domain if domain is not None else ["鸿湍笔记"]
        elif bucket_type == "i":
            domain = domain if domain is not None else ["self"]
        else:
            domain = domain or ["未分类"]
        tags = tags or []
        linked_content = content  # wikilink injection disabled; LLM adds [[]] via prompt

        # --- Pinned/protected buckets: lock importance to 10 ---
        # --- 钉选/保护桶：importance 强制锁定为 10 ---
        if pinned or protected:
            importance = 10

        # --- Build YAML frontmatter metadata / 构建元数据 ---
        # links: 桶间关联 [{"to": bucket_id, "edge": "extends|resonates_with|supersedes|contradicts|references"}]
        metadata = {
            "id": bucket_id,
            "name": bucket_name,
            "tags": tags,
            "domain": domain,
            "valence": max(0.0, min(1.0, valence)),
            "arousal": max(0.0, min(1.0, arousal)),
            "importance": max(1, min(10, importance)),
            "type": bucket_type,
            "created": now_iso(),
            "last_active": now_iso(),
            "activation_count": 0,
            "links": links or [],
        }
        if pinned:
            metadata["pinned"] = True
            metadata["pin_level"] = 2  # default L2 (scene-triggered); use trace to change
        if protected:
            metadata["protected"] = True

        # --- Assemble Markdown file (frontmatter + body) ---
        # --- 组装 Markdown 文件 ---
        post = frontmatter.Post(linked_content, **metadata)

        # --- Choose directory by type + primary domain ---
        # --- 按类型 + 主题域选择存储目录 ---
        if bucket_type == "permanent" or pinned:
            type_dir = self.permanent_dir
            if pinned and bucket_type != "permanent":
                metadata["type"] = "permanent"
        elif bucket_type == "feel":
            type_dir = self.feel_dir
        elif bucket_type == "note":
            type_dir = self.note_dir
        elif bucket_type == "i":
            type_dir = self.self_dir
        else:
            type_dir = self.dynamic_dir
        if bucket_type == "feel":
            primary_domain = "沉淀物"  # feel subfolder name
        elif bucket_type == "note":
            primary_domain = "鸿湍笔记"  # note subfolder name
        elif bucket_type == "i":
            primary_domain = "自我认知"  # self-cognition subfolder name
        else:
            primary_domain = sanitize_name(domain[0]) if domain else "未分类"
        target_dir = os.path.join(type_dir, primary_domain)
        os.makedirs(target_dir, exist_ok=True)

        # --- Filename: readable_name_bucketID.md (Obsidian friendly) ---
        # --- 文件名：可读名称_桶ID.md ---
        if bucket_name and bucket_name != bucket_id:
            filename = f"{sanitize_name(bucket_name)}_{bucket_id}.md"
        else:
            filename = f"{bucket_id}.md"
        file_path = safe_path(target_dir, filename)

        try:
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(frontmatter.dumps(post))
        except OSError as e:
            logger.error(f"Failed to write bucket file / 写入桶文件失败: {file_path}: {e}")
            raise

        logger.info(
            f"Created bucket / 创建记忆桶: {bucket_id} ({bucket_name}) → {primary_domain}/"
            + (" [PINNED]" if pinned else "") + (" [PROTECTED]" if protected else "")
        )
        return bucket_id

    # ---------------------------------------------------------
    # Read bucket content
    # 读取桶内容
    # Returns {"id", "metadata", "content", "path"} or None
    # ---------------------------------------------------------
    async def get(self, bucket_id: str) -> Optional[dict]:
        """
        Read a single bucket by ID.
        根据 ID 读取单个桶。
        """
        if not bucket_id or not isinstance(bucket_id, str):
            return None
        file_path = self._find_bucket_file(bucket_id)
        if not file_path:
            return None
        return self._load_bucket(file_path)

    # ---------------------------------------------------------
    # Move bucket between directories
    # 在目录间移动桶文件
    # ---------------------------------------------------------
    def _move_bucket(self, file_path: str, target_type_dir: str, domain: list[str] = None) -> str:
        """
        Move a bucket file to a new type directory, preserving domain subfolder.
        Returns new file path.
        """
        primary_domain = sanitize_name(domain[0]) if domain else "未分类"
        target_dir = os.path.join(target_type_dir, primary_domain)
        os.makedirs(target_dir, exist_ok=True)
        filename = os.path.basename(file_path)
        new_path = safe_path(target_dir, filename)
        if os.path.normpath(file_path) != os.path.normpath(new_path):
            os.rename(file_path, new_path)
            logger.info(f"Moved bucket / 移动记忆桶: {filename} → {target_dir}/")
        return new_path

    # ---------------------------------------------------------
    # Update bucket
    # 更新桶
    # Supports: content, tags, importance, valence, arousal, name, resolved
    # ---------------------------------------------------------
    async def update(self, bucket_id: str, **kwargs) -> bool:
        """
        Update bucket content or metadata fields.
        更新桶的内容或元数据字段。
        """
        file_path = self._find_bucket_file(bucket_id)
        if not file_path:
            return False

        try:
            post = frontmatter.load(file_path)
        except Exception as e:
            logger.warning(f"Failed to load bucket for update / 加载桶失败: {file_path}: {e}")
            return False

        # --- Pinned/protected buckets: lock importance to 10, ignore importance changes ---
        # --- 钉选/保护桶：importance 不可修改，强制保持 10 ---
        # Exception: if this very call unpins the bucket, importance IS allowed,
        # so `update(pinned=False, importance=6)` works in a single call.
        # 例外：本次调用同时解钉时，允许修改 importance（解钉+降权可一步完成）。
        is_pinned = post.get("pinned", False) or post.get("protected", False)
        will_unpin = (
            "pinned" in kwargs
            and not kwargs["pinned"]
            and not post.get("protected", False)
        )
        if is_pinned and not will_unpin:
            kwargs.pop("importance", None)  # silently ignore importance update

        # --- Update only fields that were passed in / 只改传入的字段 ---
        if "content" in kwargs:
            post.content = kwargs["content"]  # wikilink injection disabled; LLM adds [[]] via prompt
        if "tags" in kwargs:
            post["tags"] = kwargs["tags"]
        if "importance" in kwargs:
            post["importance"] = max(1, min(10, int(kwargs["importance"])))
        if "domain" in kwargs:
            post["domain"] = kwargs["domain"]
        if "valence" in kwargs:
            post["valence"] = max(0.0, min(1.0, float(kwargs["valence"])))
        if "arousal" in kwargs:
            post["arousal"] = max(0.0, min(1.0, float(kwargs["arousal"])))
        if "name" in kwargs:
            post["name"] = clean_display_name(kwargs["name"])
        if "resolved" in kwargs:
            post["resolved"] = bool(kwargs["resolved"])
        if "pinned" in kwargs:
            if kwargs["pinned"] and not post.get("pinned", False):
                # 什么时候钉上的。浮现时 48 小时内新钉的必出（pinned_surfacing.py）
                post["pinned_at"] = now_iso()
            post["pinned"] = bool(kwargs["pinned"])
            if kwargs["pinned"]:
                post["importance"] = 10  # pinned → lock importance to 10
        if "digested" in kwargs:
            post["digested"] = bool(kwargs["digested"])
        if "pin_level" in kwargs:
            post["pin_level"] = max(1, min(3, int(kwargs["pin_level"])))
        if "model_valence" in kwargs:
            post["model_valence"] = max(0.0, min(1.0, float(kwargs["model_valence"])))
        if "bot_visible" in kwargs:
            post["bot_visible"] = bool(kwargs["bot_visible"])
        if "links" in kwargs:
            post["links"] = kwargs["links"]
        if "wonder" in kwargs:
            post["wonder"] = bool(kwargs["wonder"])
            # Auto-manage domain: add/remove "wonderland"
            # 自动管理 domain：添加/移除 "wonderland"
            cur_domain = list(post.get("domain", []))
            if kwargs["wonder"] and "wonderland" not in cur_domain:
                cur_domain.append("wonderland")
                post["domain"] = cur_domain
            elif not kwargs["wonder"] and "wonderland" in cur_domain:
                cur_domain.remove("wonderland")
                post["domain"] = cur_domain

        # --- Auto-refresh activation time / 自动刷新激活时间 ---
        post["last_active"] = now_iso()

        try:
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(frontmatter.dumps(post))
        except OSError as e:
            logger.error(f"Failed to write bucket update / 写入桶更新失败: {file_path}: {e}")
            return False

        # --- Auto-move: pinned → permanent/ ---
        # --- 自动移动：钉选 → permanent/ ---
        # NOTE: resolved buckets are NOT auto-archived here.
        # They stay in dynamic/ and decay naturally until score < threshold.
        # 注意：resolved 桶不在此自动归档，留在 dynamic/ 随衰减引擎自然归档。
        domain = post.get("domain", ["未分类"])
        if kwargs.get("pinned") and post.get("type") != "permanent":
            post["prev_type"] = post.get("type", "dynamic")  # remember origin / 记住原 type，解钉时还原
            post["type"] = "permanent"
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(frontmatter.dumps(post))
            self._move_bucket(file_path, self.permanent_dir, domain)

        # --- Auto-move (mirror): unpinned → original type + dir ---
        # --- 自动移动（镜像）：解钉 → 还原 type 并搬回原目录 ---
        # Without this, unpinning only flips the flag: type stays "permanent",
        # so calculate_score keeps returning 999 and the decay engine keeps
        # skipping the bucket forever (the "zombie 999" bug).
        # 没有这段，解钉只翻 pinned 标志位：type 仍是 permanent，
        # calculate_score 持续返回 999，衰减引擎永远跳过它（999 僵尸桶 bug）。
        if (
            "pinned" in kwargs
            and not kwargs["pinned"]
            and not post.get("protected", False)
            and post.get("type") == "permanent"
        ):
            restored_type = post.get("prev_type", "dynamic")
            post["type"] = restored_type
            post.metadata.pop("prev_type", None)
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(frontmatter.dumps(post))
            if restored_type == "feel":
                self._move_bucket(file_path, self.feel_dir, ["沉淀物"])
            else:
                self._move_bucket(file_path, self.dynamic_dir, domain)
            logger.info(f"Unpinned & demoted / 解钉降级: {bucket_id} → {restored_type}")

        logger.info(f"Updated bucket / 更新记忆桶: {bucket_id}")
        return True

    # ---------------------------------------------------------
    # Add a link between buckets (append to existing links array)
    # 给桶追加一条关联边
    # edge types: extends, resonates_with, supersedes, contradicts, references, feels
    # ---------------------------------------------------------
    async def add_link(self, bucket_id: str, to_id: str, edge: str = "extends") -> bool:
        """
        Append a link to bucket's links array without duplicating.
        给指定桶追加一条关联边，不重复。
        """
        file_path = self._find_bucket_file(bucket_id)
        if not file_path:
            return False
        try:
            post = frontmatter.load(file_path)
            links = list(post.get("links", []))
            # deduplicate: same to + same edge = skip
            for existing in links:
                if existing.get("to") == to_id and existing.get("edge") == edge:
                    return True  # already exists
            links.append({"to": to_id, "edge": edge})
            post["links"] = links
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(frontmatter.dumps(post))
            logger.info(f"Added link / 添加关联: {bucket_id} --{edge}--> {to_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to add link / 添加关联失败: {bucket_id}: {e}")
            return False

    # ---------------------------------------------------------
    # Wikilink injection — DISABLED
    # 自动添加 Obsidian 双链 — 已禁用
    # Now handled by LLM prompts (Gemini adds [[]] for proper nouns)
    # 现在由 LLM prompt 处理（Gemini 对人名/地名/专有名词加 [[]]）
    # ---------------------------------------------------------
    # def _apply_wikilinks(self, content, tags, domain, name): ...
    # def _collect_wikilink_keywords(self, content, tags, domain, name): ...
    # def _normalize_keywords(self, keywords): ...
    # def _extract_auto_keywords(self, content): ...

    # ---------------------------------------------------------
    # Delete bucket
    # 删除桶
    # ---------------------------------------------------------
    async def delete(self, bucket_id: str) -> bool:
        """
        Delete a memory bucket file.
        删除指定的记忆桶文件。
        """
        file_path = self._find_bucket_file(bucket_id)
        if not file_path:
            return False

        try:
            os.remove(file_path)
        except OSError as e:
            logger.error(f"Failed to delete bucket file / 删除桶文件失败: {file_path}: {e}")
            return False

        logger.info(f"Deleted bucket / 删除记忆桶: {bucket_id}")
        return True

    # ---------------------------------------------------------
    # Touch bucket (refresh activation time + increment count)
    # 触碰桶（刷新激活时间 + 累加激活次数）
    # Called on every recall hit; affects decay score.
    # 每次检索命中时调用，影响衰减得分。
    # ---------------------------------------------------------
    async def touch(self, bucket_id: str) -> None:
        """
        Update a bucket's last activation time and count.
        更新桶的最后激活时间和激活次数。
        2026-12-30：时间涟漪删掉了。它给「时间相邻」的五只桶加分，实际按
        文件夹顺序取前五只，总是同几只；最近的事现在有自己的座位。
        """
        file_path = self._find_bucket_file(bucket_id)
        if not file_path:
            return

        try:
            post = frontmatter.load(file_path)
            post["last_active"] = now_iso()
            post["activation_count"] = post.get("activation_count", 0) + 1

            with open(file_path, "w", encoding="utf-8") as f:
                f.write(frontmatter.dumps(post))
        except Exception as e:
            logger.warning(f"Failed to touch bucket / 触碰桶失败: {bucket_id}: {e}")

    async def record_hits(self, bucket_ids: list[str]) -> None:
        """
        刀二 · breath 命中埋点 (手术单 2026-07-11)
        Write back last_hit_at (ISO) + hit_count (+1) for buckets that
        actually made it into breath's returned content. Called fire-and-
        forget AFTER breath assembles its reply — every failure here is
        swallowed silently and must NEVER block or break the breath path.
        Old buckets without these fields = "never hit"; no migration script.
        只有真正进入返回内容的桶算命中；pulse 全量列表不算。
        """
        for bucket_id in bucket_ids or []:
            try:
                file_path = self._find_bucket_file(bucket_id)
                if not file_path:
                    continue
                post = frontmatter.load(file_path)
                post["last_hit_at"] = now_iso()
                try:
                    post["hit_count"] = int(post.get("hit_count", 0) or 0) + 1
                except (TypeError, ValueError):
                    post["hit_count"] = 1
                with open(file_path, "w", encoding="utf-8") as f:
                    f.write(frontmatter.dumps(post))
            except Exception as e:
                logger.debug(f"record_hits silent fail / 命中回写静默失败: {bucket_id}: {e}")

    # ---------------------------------------------------------
    # Multi-dimensional search (core feature)
    # 多维搜索（核心功能）
    #
    # Strategy: domain pre-filter → weighted multi-dim ranking
    # 策略：主题域预筛 → 多维加权精排
    #
    # Ranking formula:
    #   total = topic(×w_topic) + emotion(×w_emotion)
    #           + time(×w_time) + importance(×w_importance)
    #
    # Per-dimension scores (normalized to 0~1):
    #   topic     = rapidfuzz weighted match (name/tags/domain/body)
    #   emotion   = 1 - Euclidean distance (query v/a vs bucket v/a)
    #   time      = e^(-0.02 × days) (recent memories first)
    #   importance = importance / 10
    # ---------------------------------------------------------
    async def search(
        self,
        query: str,
        limit: int = None,
        domain_filter: list[str] = None,
        query_valence: float = None,
        query_arousal: float = None,
        include_archive: bool = False,
        include_trench: bool = False,
    ) -> list[dict]:
        """
        Multi-dimensional indexed search for memory buckets.
        多维索引搜索记忆桶。

        domain_filter: pre-filter by domain (None = search all)
        query_valence/arousal: emotion coordinates for resonance scoring
        include_archive: 归档桶也搜，排序上让活着的桶先
        include_trench: 海沟桶也搜。只给面板用，调用方必须自己藏好正文
        """
        if not query or not query.strip():
            return []

        limit = limit or self.max_results
        all_buckets = await self.list_all(
            include_archive=include_archive, include_trench=include_trench,
        )

        if not all_buckets:
            return []

        # --- Layer 1: domain pre-filter (fast scope reduction) ---
        # --- 第一层：主题域预筛（快速缩小范围）---
        if domain_filter:
            filter_set = {d.lower() for d in domain_filter}
            candidates = [
                b for b in all_buckets
                if {d.lower() for d in b["metadata"].get("domain", [])} & filter_set
            ]
            # Fall back to full search if pre-filter yields nothing
            # 预筛为空则回退全量搜索
            if not candidates:
                candidates = all_buckets
        else:
            candidates = all_buckets

        # --- Layer 1.5: embedding pre-filter (optional, reduces multi-dim ranking set) ---
        # --- 第1.5层：embedding 预筛（可选，缩小精排候选集）---
        if self.embedding_engine and self.embedding_engine.enabled:
            try:
                vector_results = await self.embedding_engine.search_similar(query, top_k=50)
                if vector_results:
                    vector_ids = {bid for bid, _ in vector_results}
                    # 字面上就写着这个词的桶不许被预筛掉：向量前 50 名装不下所有桶
                    emb_candidates = [
                        b for b in candidates
                        if b["id"] in vector_ids or self._mentions(query, b)
                    ]
                    if emb_candidates:  # only replace if there's non-empty overlap
                        candidates = emb_candidates
                    # else: keep original candidates as fallback
            except Exception as e:
                logger.warning(f"Embedding pre-filter failed, using fuzzy only / embedding 预筛失败: {e}")

        # --- Layer 2: weighted multi-dim ranking ---
        # --- 第二层：多维加权精排 ---
        scored = []
        for bucket in candidates:
            meta = bucket.get("metadata", {})

            try:
                # Dim 1: topic relevance (fuzzy text, 0~1)
                topic_score = self._calc_topic_score(query, bucket)

                # Dim 2: emotion resonance (coordinate distance, 0~1)
                emotion_score = self._calc_emotion_score(
                    query_valence, query_arousal, meta
                )

                # Dim 3: time proximity (exponential decay, 0~1)
                time_score = self._calc_time_score(meta)

                # Dim 4: importance (direct normalization)
                importance_score = max(1, min(10, int(meta.get("importance", 5)))) / 10.0

                # --- Weighted sum / 加权求和 ---
                total = (
                    topic_score * self.w_topic
                    + emotion_score * self.w_emotion
                    + time_score * self.w_time
                    + importance_score * self.w_importance
                )
                # Normalize to 0~100 for readability
                weight_sum = self.w_topic + self.w_emotion + self.w_time + self.w_importance
                normalized = (total / weight_sum) * 100 if weight_sum > 0 else 0

                # Threshold check uses raw (pre-penalty) score so resolved buckets
                # 阈值用原始分数判定，确保 resolved 桶在关键词命中时仍可被搜出
                # remain reachable by keyword (penalty applied only to ranking).
                if normalized >= self.fuzzy_threshold:
                    # Resolved buckets get ranking penalty (but still reachable by keyword)
                    # 已解决的桶仅在排序时降权
                    if meta.get("resolved", False):
                        normalized *= 0.3
                    if meta.get("type") == "archived":
                        normalized *= ARCHIVED_RANK_FACTOR
                    bucket["score"] = round(normalized, 2)
                    scored.append(bucket)
            except Exception as e:
                logger.warning(
                    f"Scoring failed for bucket {bucket.get('id', '?')} / "
                    f"桶评分失败: {e}"
                )
                continue

        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[:limit]

    @staticmethod
    def _mentions(query: str, bucket: dict) -> bool:
        """标题、标签或正文里原样出现了 query。"""
        q = query.strip().lower()
        meta = bucket.get("metadata", {})
        return (
            q in str(meta.get("name", "")).lower()
            or any(q in str(t).lower() for t in meta.get("tags") or [])
            or q in str(bucket.get("content", "")).lower()
        )

    # ---------------------------------------------------------
    # Topic relevance sub-score:
    # name(×3) + domain(×2.5) + tags(×2) + body(×1)
    # 文本相关性子分：桶名(×3) + 主题域(×2.5) + 标签(×2) + 正文(×1)
    # ---------------------------------------------------------
    def _calc_topic_score(self, query: str, bucket: dict) -> float:
        """
        Calculate text dimension relevance score (0~1).
        计算文本维度的相关性得分。
        """
        meta = bucket.get("metadata", {})

        name_score = fuzz.partial_ratio(query, meta.get("name", "")) * 3
        domain_score = (
            max(
                (fuzz.partial_ratio(query, d) for d in meta.get("domain", [])),
                default=0,
            )
            * 2.5
        )
        tag_score = (
            max(
                (fuzz.partial_ratio(query, tag) for tag in meta.get("tags", [])),
                default=0,
            )
            * 2
        )
        content_score = fuzz.partial_ratio(query, bucket.get("content", "")[:1000]) * self.content_weight

        return (name_score + domain_score + tag_score + content_score) / (100 * (3 + 2.5 + 2 + self.content_weight))

    # ---------------------------------------------------------
    # Emotion resonance sub-score:
    # Based on Russell circumplex Euclidean distance
    # 情感共鸣子分：基于环形情感模型的欧氏距离
    # No emotion in query → neutral 0.5 (doesn't affect ranking)
    # ---------------------------------------------------------
    def _calc_emotion_score(
        self, q_valence: float, q_arousal: float, meta: dict
    ) -> float:
        """
        Calculate emotion resonance score (0~1, closer = higher).
        计算情感共鸣度（0~1，越近越高）。
        """
        if q_valence is None or q_arousal is None:
            return 0.5  # No emotion coordinates → neutral / 无情感坐标时给中性分

        try:
            b_valence = float(meta.get("valence", 0.5))
            b_arousal = float(meta.get("arousal", 0.3))
        except (ValueError, TypeError):
            return 0.5

        # Euclidean distance, max sqrt(2) ≈ 1.414
        dist = math.sqrt((q_valence - b_valence) ** 2 + (q_arousal - b_arousal) ** 2)
        return max(0.0, 1.0 - dist / 1.414)

    # ---------------------------------------------------------
    # Time proximity sub-score:
    # More recent activation → higher score
    # 时间亲近子分：距上次激活越近分越高
    # ---------------------------------------------------------
    def _calc_time_score(self, meta: dict) -> float:
        """
        Calculate time proximity score (0~1, more recent = higher).
        计算时间亲近度。
        """
        last_active_str = meta.get("last_active", meta.get("created", ""))
        try:
            last_active = datetime.fromisoformat(str(last_active_str))
            days = max(0.0, (datetime.now() - last_active).total_seconds() / 86400)
        except (ValueError, TypeError):
            days = 30
        return math.exp(-0.02 * days)

    # ---------------------------------------------------------
    # List all buckets
    # 列出所有桶
    # ---------------------------------------------------------
    async def list_all(self, include_archive: bool = False,
                       include_trench: bool = False) -> list[dict]:
        """
        Recursively walk directories (including domain subdirs), list all buckets.
        递归遍历目录（含域子目录），列出所有记忆桶。
        include_trench 只给面板和导出用；任何会让记忆浮上来的路径都不许开。
        """
        buckets = []

        dirs = [self.permanent_dir, self.dynamic_dir, self.feel_dir, self.note_dir, self.self_dir]
        if include_archive:
            dirs.append(self.archive_dir)
        if include_trench:
            dirs.append(self.trench_dir)

        for dir_path in dirs:
            if not os.path.exists(dir_path):
                continue
            for root, _, files in os.walk(dir_path):
                for filename in files:
                    if not filename.endswith(".md"):
                        continue
                    file_path = os.path.join(root, filename)
                    bucket = self._load_bucket(file_path)
                    if bucket:
                        buckets.append(bucket)

        # Forget files that were moved or deleted / 清掉已移走或删除的文件
        if include_archive:
            live = {b["path"] for b in buckets}
            for path in list(self._parse_cache):
                if path not in live:
                    self._parse_cache.pop(path, None)

        return buckets

    # ---------------------------------------------------------
    # Statistics (counts per category + total size)
    # 统计信息（各分类桶数量 + 总体积）
    # ---------------------------------------------------------
    async def get_stats(self) -> dict:
        """
        Return memory bucket statistics (including domain subdirs).
        返回记忆桶的统计数据。
        """
        stats = {
            "permanent_count": 0,
            "dynamic_count": 0,
            "archive_count": 0,
            "feel_count": 0,
            "note_count": 0,
            "i_count": 0,
            "trench_count": 0,
            "total_size_kb": 0.0,
            "domains": {},
        }

        for subdir, key in [
            (self.permanent_dir, "permanent_count"),
            (self.dynamic_dir, "dynamic_count"),
            (self.archive_dir, "archive_count"),
            (self.feel_dir, "feel_count"),
            (self.note_dir, "note_count"),
            (self.self_dir, "i_count"),
        ]:
            if not os.path.exists(subdir):
                continue
            for root, _, files in os.walk(subdir):
                for f in files:
                    if f.endswith(".md"):
                        stats[key] += 1
                        fpath = os.path.join(root, f)
                        try:
                            stats["total_size_kb"] += os.path.getsize(fpath) / 1024
                        except OSError:
                            pass
                        # Per-domain counts / 每个域的桶数量
                        domain_name = os.path.basename(root)
                        if domain_name != os.path.basename(subdir):
                            stats["domains"][domain_name] = stats["domains"].get(domain_name, 0) + 1

        # 海沟只报数字，不进主题统计
        for _, _, files in os.walk(self.trench_dir):
            stats["trench_count"] += sum(f.endswith(".md") for f in files)

        return stats

    # ---------------------------------------------------------
    # 海沟 (2027-01-02)
    # 在不在海沟只看文件躺在哪个目录，没有标志位会和位置对不上。
    # ---------------------------------------------------------
    def _in_trench(self, file_path: str) -> bool:
        return Path(self.trench_dir) in Path(file_path).parents

    async def get_trench(self, bucket_id: str) -> Optional[dict]:
        """按 ID 取一只海沟桶；不在海沟返回 None。"""
        path = self._find_bucket_file(bucket_id, [self.trench_dir])
        return self._load_bucket(path) if path else None

    async def find_trench(self, query: str) -> list[dict]:
        """精确检索：只认完整 ID 或完整标题（不分大小写），差一个字都不算。"""
        q = (query or "").strip().casefold()
        if not q:
            return []
        # 新桶标题原样存（带斜杠）；2027-01-02 以前的桶存的是 sanitize_name 过的，两种写法都认
        wanted = {q, sanitize_name(query).casefold()}
        found = []
        for root, _, files in os.walk(self.trench_dir):
            for filename in files:
                if not filename.endswith(".md"):
                    continue
                b = self._load_bucket(os.path.join(root, filename))
                if b and (
                    str(b["id"]).casefold() == q
                    or str(b["metadata"].get("name", "")).strip().casefold() in wanted
                ):
                    found.append(b)
        return found

    async def sink(self, bucket_id: str) -> bool:
        """沉进海沟。"""
        path = self._find_bucket_file(bucket_id)
        if not path:
            return False
        return self._relocate(path, self.base_dir, self.trench_dir, "trench_at")

    async def raise_from_trench(self, bucket_id: str) -> bool:
        """从海沟捞回原来的位置。"""
        path = self._find_bucket_file(bucket_id, [self.trench_dir])
        if not path:
            return False
        # 刷新 last_active，免得刚捞回来就被衰减引擎扫进归档
        return self._relocate(path, self.trench_dir, self.base_dir, "last_active")

    def _relocate(self, path: str, from_dir: str, to_dir: str, stamp_field: str) -> bool:
        try:
            post = frontmatter.load(path)
            post.metadata.pop("trench_at", None)
            post[stamp_field] = now_iso()
            dest = os.path.join(to_dir, os.path.relpath(path, from_dir))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            # 先搬再写：中途断电也只会有一份，不会两边各留一只
            shutil.move(path, dest)
            with open(dest, "w", encoding="utf-8") as f:
                f.write(frontmatter.dumps(post))
        except Exception as e:
            logger.error(f"Trench move failed / 海沟搬运失败: {path}: {e}")
            return False
        self._parse_cache.pop(path, None)
        return True

    # ---------------------------------------------------------
    # Archive bucket (move from permanent/dynamic into archive)
    # 归档桶（从 permanent/dynamic 移入 archive）
    # Called by decay engine to simulate "forgetting"
    # 由衰减引擎调用，模拟"遗忘"
    # ---------------------------------------------------------
    async def archive(self, bucket_id: str) -> bool:
        """
        Move a bucket into the archive directory (preserving domain subdirs).
        将指定桶移入归档目录（保留域子目录结构）。
        """
        file_path = self._find_bucket_file(bucket_id)
        if not file_path:
            return False

        try:
            # Read once, get domain info and update type / 一次性读取
            post = frontmatter.load(file_path)
            domain = post.get("domain", ["未分类"])
            primary_domain = sanitize_name(domain[0]) if domain else "未分类"
            archive_subdir = os.path.join(self.archive_dir, primary_domain)
            os.makedirs(archive_subdir, exist_ok=True)

            dest = safe_path(archive_subdir, os.path.basename(file_path))

            # Update type marker then move file / 更新类型标记后移动文件
            post["type"] = "archived"
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(frontmatter.dumps(post))

            # Use shutil.move for cross-filesystem safety
            # 使用 shutil.move 保证跨文件系统安全
            shutil.move(file_path, str(dest))
        except Exception as e:
            logger.error(
                f"Failed to archive bucket / 归档桶失败: {bucket_id}: {e}"
            )
            return False

        logger.info(f"Archived bucket / 归档记忆桶: {bucket_id} → archive/{primary_domain}/")
        return True

    # ---------------------------------------------------------
    # Internal: find bucket file across all three directories
    # 内部：在三个目录中查找桶文件
    # ---------------------------------------------------------
    def _find_bucket_file(self, bucket_id: str, dirs: list[str] = None) -> Optional[str]:
        """
        Recursively search permanent/dynamic/archive for a bucket file
        matching the given ID.
        在 permanent/dynamic/archive 中递归查找指定 ID 的桶文件。
        默认不找海沟；要找海沟得显式传 dirs=[self.trench_dir]。
        """
        if not bucket_id:
            return None
        for dir_path in dirs or [self.permanent_dir, self.dynamic_dir, self.archive_dir, self.feel_dir, self.note_dir, self.self_dir]:
            if not os.path.exists(dir_path):
                continue
            for root, _, files in os.walk(dir_path):
                for fname in files:
                    if not fname.endswith(".md"):
                        continue
                    # Match by exact ID segment in filename
                    # 通过文件名中的 ID 片段精确匹配
                    name_part = fname[:-3]  # remove .md
                    if name_part == bucket_id or name_part.endswith(f"_{bucket_id}"):
                        return os.path.join(root, fname)
        return None

    # ---------------------------------------------------------
    # Internal: load bucket data from .md file
    # 内部：从 .md 文件加载桶数据
    # ---------------------------------------------------------
    def _load_bucket(self, file_path: str) -> Optional[dict]:
        """
        Parse a Markdown file and return structured bucket data.
        解析 Markdown 文件，返回桶的结构化数据。
        """
        try:
            # Parsing YAML is the expensive part, so reuse the parsed result while
            # the file's mtime and size are unchanged. Stat before reading: a write
            # in between then only causes one extra re-parse, never a stale hit.
            # 文件没变就复用上次的解析结果；任何写入都会改 mtime，自动失效。
            stat = os.stat(file_path)
            stamp = (stat.st_mtime_ns, stat.st_size)
            cached = self._parse_cache.get(file_path)
            if cached is None or cached[0] != stamp:
                post = frontmatter.load(file_path)
                cached = (stamp, dict(post.metadata), post.content)
                self._parse_cache[file_path] = cached
            _, metadata, content = cached
            # Callers may edit the metadata, so never hand out the cached one.
            # 调用方可能会改 metadata，所以每次给一份拷贝。
            meta = {
                k: copy.deepcopy(v) if isinstance(v, (list, dict)) else v
                for k, v in metadata.items()
            }
            meta.pop("trench", None)
            if self._in_trench(file_path):
                meta["trench"] = True
            return {
                "id": metadata.get("id", Path(file_path).stem),
                "metadata": meta,
                "content": content,
                "path": file_path,
            }
        except Exception as e:
            logger.warning(
                f"Failed to load bucket file / 加载桶文件失败: {file_path}: {e}"
            )
            return None
