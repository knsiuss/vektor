import hashlib
import json
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import and_, bindparam, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from core.config.settings import get_settings
from modules.identity.principal import Principal
from modules.knowledge import scoring
from modules.knowledge.chunker import chunk_text, semantic_chunk_text
from modules.knowledge.models import DocumentGrant, KnowledgeChunk, KnowledgeDocument
from modules.knowledge.schemas import DocumentSummary, RetrievedChunk
from modules.model_gateway.embeddings import EmbeddingProvider


class DuplicateDocumentError(Exception):
    """Raised when a document with identical content already exists."""

    def __init__(
        self,
        existing_id: str,
        title: str,
        *,
        redact_metadata: bool = False,
    ) -> None:
        if redact_metadata:
            super().__init__("A document with identical content already exists in this workspace.")
        else:
            super().__init__(f"Document '{title}' already exists with id '{existing_id}'.")
        self.existing_id = existing_id


class DocumentNotFoundError(Exception):
    """Raised when a document does not exist or is not visible to the caller."""


class DocumentAccessDeniedError(Exception):
    """Raised when the caller can read a document but may not change it."""


class KnowledgeRepository:
    """Async repository for ingesting documents and executing hybrid vector retrieval."""

    def __init__(
        self,
        session: AsyncSession,
        embedding_provider: EmbeddingProvider,
        principal: Principal,
    ) -> None:
        self._session = session
        self._embeddings = embedding_provider
        self._principal = principal

    def _visible_filter(self) -> ColumnElement[bool]:
        """Documents the caller may read: own, tenant-wide, or explicitly granted."""
        principal = self._principal
        granted = (
            select(DocumentGrant.id)
            .where(
                DocumentGrant.document_id == KnowledgeDocument.id,
                DocumentGrant.grantee_id == principal.user_id,
            )
            .exists()
        )
        return and_(
            KnowledgeDocument.tenant_id == principal.tenant_id,
            or_(
                KnowledgeDocument.owner_id == principal.user_id,
                KnowledgeDocument.visibility == "tenant",
                and_(KnowledgeDocument.visibility == "shared", granted),
            ),
        )

    def _can_manage(self, document: KnowledgeDocument) -> bool:
        """Owners and tenant admins may change sharing and delete a document."""
        if document.tenant_id != self._principal.tenant_id:
            return False
        return document.owner_id == self._principal.user_id or self._principal.is_admin

    async def ingest_document(
        self,
        *,
        title: str,
        content: str,
        source: str = "manual",
        visibility: str = "private",
        source_url: str | None = None,
        doc_type: str | None = None,
        service: str | None = None,
        environment: str | None = None,
    ) -> DocumentSummary:
        """Chunk, embed, and persist a document with per-tenant SHA-256 deduplication."""
        clean_title = title.strip()[:255] or "Untitled Document"
        normalized_content = content.strip()
        content_hash = hashlib.sha256(normalized_content.encode("utf-8")).hexdigest()
        principal = self._principal

        existing = await self._find_by_hash(content_hash)
        if existing is not None:
            is_hidden_private = (
                existing.visibility == "private" and existing.owner_id != principal.user_id
            )
            raise DuplicateDocumentError(
                existing_id=existing.id,
                title=existing.title,
                redact_metadata=is_hidden_private,
            )

        if get_settings().knowledge_chunking_strategy == "semantic":
            segments = await semantic_chunk_text(
                normalized_content,
                embed_fn=self._embeddings.embed_texts,
                document_title=clean_title,
            )
        else:
            segments = chunk_text(normalized_content, document_title=clean_title)
        vectors = await self._embeddings.embed_texts(segments)

        document = KnowledgeDocument(
            title=clean_title,
            source=source.strip()[:255] or "manual",
            content_hash=content_hash,
            embedding_model=self._embeddings.embedding_model,
            tenant_id=principal.tenant_id,
            owner_id=principal.user_id,
            visibility=visibility,
            source_url=source_url,
            doc_type=doc_type.strip()[:64] if doc_type and doc_type.strip() else None,
            service=service.strip()[:64] if service and service.strip() else None,
            environment=environment.strip()[:64] if environment and environment.strip() else None,
            last_synced_at=datetime.now(UTC),
            chunks=[],
        )
        self._session.add(document)
        await self._session.flush()

        for idx, (segment, vector) in enumerate(zip(segments, vectors, strict=True)):
            chunk = KnowledgeChunk(
                document_id=document.id,
                chunk_index=idx,
                content=segment,
                embedding_json=json.dumps(vector),
                tenant_id=principal.tenant_id,
            )
            self._session.add(chunk)

        await self._session.flush()
        if self._is_postgres() and vectors:
            await self._sync_pgvectors(document.id, vectors)
        return DocumentSummary(
            id=document.id,
            title=document.title,
            source=document.source,
            embedding_model=document.embedding_model,
            chunk_count=len(segments),
            created_at=document.created_at,
            owner_id=document.owner_id,
            visibility=document.visibility,
            source_url=document.source_url,
            doc_type=document.doc_type,
            service=document.service,
            environment=document.environment,
            last_synced_at=document.last_synced_at,
            is_stale=False,
        )

    async def list_documents(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[DocumentSummary]:
        """List documents the caller may read, with their indexed chunk counts."""
        stmt = (
            select(
                KnowledgeDocument,
                func.count(KnowledgeChunk.id).label("chunk_count"),
            )
            .outerjoin(KnowledgeChunk, KnowledgeChunk.document_id == KnowledgeDocument.id)
            .where(self._visible_filter())
            .group_by(KnowledgeDocument.id)
            .order_by(KnowledgeDocument.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            DocumentSummary(
                id=doc.id,
                title=doc.title,
                source=doc.source,
                embedding_model=doc.embedding_model,
                chunk_count=int(count),
                created_at=doc.created_at,
                owner_id=doc.owner_id,
                visibility=doc.visibility,
                source_url=doc.source_url,
                doc_type=doc.doc_type,
                service=doc.service,
                environment=doc.environment,
                last_synced_at=doc.last_synced_at,
                is_stale=self._is_stale(doc),
            )
            for doc, count in rows
        ]

    async def get_document(self, document_id: str) -> KnowledgeDocument:
        """Return a visible document, or raise when it does not exist for this caller."""
        stmt = select(KnowledgeDocument).where(
            KnowledgeDocument.id == document_id,
            self._visible_filter(),
        )
        document = (await self._session.execute(stmt)).scalar_one_or_none()
        if document is None:
            raise DocumentNotFoundError(document_id)
        return document

    def _is_stale(self, document: KnowledgeDocument) -> bool:
        """True when the document has not been re-indexed within the freshness window."""
        synced = document.last_synced_at or document.created_at
        if synced.tzinfo is None:
            synced = synced.replace(tzinfo=UTC)
        return (datetime.now(UTC) - synced).days > get_settings().retrieval_stale_days

    async def reindex_document(self, document_id: str) -> DocumentSummary:
        """Re-embed the stored chunks, for example after switching embedding models."""
        document = await self.get_document(document_id)
        if not self._can_manage(document):
            raise DocumentAccessDeniedError(document_id)

        stmt = (
            select(KnowledgeChunk)
            .where(KnowledgeChunk.document_id == document.id)
            .order_by(KnowledgeChunk.chunk_index)
        )
        chunks = list((await self._session.execute(stmt)).scalars().all())
        if not chunks:
            raise DocumentNotFoundError(document_id)

        vectors = await self._embeddings.embed_texts([chunk.content for chunk in chunks])
        for chunk, vector in zip(chunks, vectors, strict=True):
            chunk.embedding_json = json.dumps(vector)
        document.embedding_model = self._embeddings.embedding_model
        document.last_synced_at = datetime.now(UTC)
        await self._session.flush()

        if self._is_postgres():
            await self._sync_pgvectors(document.id, vectors)
        return await self._summary_for(document)

    async def delete_document(self, document_id: str) -> KnowledgeDocument:
        """Delete a document the caller manages and return it so callers can audit."""
        document = await self.get_document(document_id)
        if not self._can_manage(document):
            raise DocumentAccessDeniedError(document_id)
        await self._session.delete(document)
        await self._session.flush()
        return document

    async def set_visibility(self, document_id: str, visibility: str) -> DocumentSummary:
        """Change who can read a document the caller manages."""
        document = await self.get_document(document_id)
        if not self._can_manage(document):
            raise DocumentAccessDeniedError(document_id)
        document.visibility = visibility
        await self._session.flush()
        return await self._summary_for(document)

    async def add_grant(self, document_id: str, grantee_id: str) -> DocumentGrant:
        """Share a document with one user and switch it to shared visibility."""
        document = await self.get_document(document_id)
        if not self._can_manage(document):
            raise DocumentAccessDeniedError(document_id)

        existing = (
            await self._session.execute(
                select(DocumentGrant).where(
                    DocumentGrant.document_id == document_id,
                    DocumentGrant.grantee_id == grantee_id,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing

        grant = DocumentGrant(
            document_id=document.id,
            tenant_id=document.tenant_id,
            grantee_id=grantee_id,
            permission="read",
            created_by=self._principal.user_id,
        )
        self._session.add(grant)
        document.visibility = "shared"
        await self._session.flush()
        return grant

    async def list_grants(self, document_id: str) -> list[DocumentGrant]:
        """List the people a document is shared with."""
        document = await self.get_document(document_id)
        if not self._can_manage(document):
            raise DocumentAccessDeniedError(document_id)
        rows = await self._session.execute(
            select(DocumentGrant)
            .where(DocumentGrant.document_id == document_id)
            .order_by(DocumentGrant.created_at)
        )
        return list(rows.scalars().all())

    async def remove_grant(self, document_id: str, grantee_id: str) -> None:
        """Revoke one user's access, raising when no such grant exists."""
        document = await self.get_document(document_id)
        if not self._can_manage(document):
            raise DocumentAccessDeniedError(document_id)
        grant = (
            await self._session.execute(
                select(DocumentGrant).where(
                    DocumentGrant.document_id == document_id,
                    DocumentGrant.grantee_id == grantee_id,
                )
            )
        ).scalar_one_or_none()
        if grant is None:
            raise DocumentNotFoundError(grantee_id)
        await self._session.delete(grant)
        await self._session.flush()

    async def hybrid_search(
        self,
        *,
        query: str,
        top_k: int = 4,
        min_score: float = 0.2,
        document_ids: Sequence[str] | None = None,
        service: str | None = None,
        environment: str | None = None,
        doc_type: str | None = None,
    ) -> list[RetrievedChunk]:
        """Rank chunks using a weighted blend of cosine similarity and lexical overlap."""
        clean_query = query.strip()
        if not clean_query:
            return []
        if document_ids is not None and len(document_ids) == 0:
            return []
        if not await self._has_visible_chunks(
            document_ids, doc_type=doc_type, service=service, environment=environment
        ):
            return []

        query_vector = await self._embed_query(clean_query)
        if self._is_postgres():
            return await self._postgres_hybrid_search(
                query=clean_query,
                query_vector=query_vector,
                top_k=top_k,
                min_score=min_score,
                document_ids=document_ids,
                doc_type=doc_type,
                service=service,
                environment=environment,
            )

        stmt = (
            select(
                KnowledgeChunk.document_id,
                KnowledgeChunk.chunk_index,
                KnowledgeChunk.content,
                KnowledgeChunk.embedding_json,
                KnowledgeDocument.title,
                KnowledgeDocument.last_synced_at,
                KnowledgeDocument.embedding_model,
            )
            .join(
                KnowledgeDocument,
                KnowledgeDocument.id == KnowledgeChunk.document_id,
            )
            .where(self._visible_filter())
        )
        if document_ids is not None:
            stmt = stmt.where(KnowledgeChunk.document_id.in_(list(document_ids)))
        if doc_type:
            stmt = stmt.where(KnowledgeDocument.doc_type == doc_type)
        if service:
            stmt = stmt.where(KnowledgeDocument.service == service)
        if environment:
            stmt = stmt.where(KnowledgeDocument.environment == environment)

        rows = (await self._session.execute(stmt)).all()
        if not rows:
            return []

        query_tokens = scoring.tokens(clean_query)
        query_norm = scoring.norm(query_vector)

        scored: list[RetrievedChunk] = []
        for row in rows:
            version = row.last_synced_at.isoformat() if row.last_synced_at else ""
            vector = scoring.cached(
                (
                    row.document_id,
                    version,
                    row.embedding_model,
                    row.chunk_index,
                ),
                row.embedding_json,
            )
            semantic = scoring.cosine(query_vector, query_norm, vector)
            # The lexical term cannot exceed 1.0, so a chunk that fails on that
            # bound cannot reach min_score however well its text overlaps.
            if scoring.best_possible(semantic) < min_score:
                continue
            lexical = scoring.lexical(query_tokens, row.content)
            combined = scoring.combined(semantic, lexical)
            if combined >= min_score:
                scored.append(
                    RetrievedChunk(
                        document_id=row.document_id,
                        document_title=row.title,
                        chunk_index=row.chunk_index,
                        content=row.content,
                        semantic_score=round(semantic, 4),
                        lexical_score=round(lexical, 4),
                        score=combined,
                    )
                )

        scored.sort(key=lambda item: item.score, reverse=True)
        return scored[:top_k]

    async def list_visible_documents_for_audit(self) -> list[KnowledgeDocument]:
        """Return only documents readable by the caller, preventing private metadata leaks."""
        stmt = select(KnowledgeDocument).where(self._visible_filter())
        return list((await self._session.execute(stmt)).scalars().all())

    async def _has_visible_chunks(
        self,
        document_ids: Sequence[str] | None,
        *,
        doc_type: str | None = None,
        service: str | None = None,
        environment: str | None = None,
    ) -> bool:
        """True when at least one readable chunk exists, without loading any of them."""
        if document_ids is not None and len(document_ids) == 0:
            return False
        stmt = (
            select(KnowledgeChunk.id)
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
            .where(self._visible_filter())
            .limit(1)
        )
        if document_ids is not None:
            stmt = stmt.where(KnowledgeChunk.document_id.in_(list(document_ids)))
        if doc_type:
            stmt = stmt.where(KnowledgeDocument.doc_type == doc_type)
        if service:
            stmt = stmt.where(KnowledgeDocument.service == service)
        if environment:
            stmt = stmt.where(KnowledgeDocument.environment == environment)
        return (await self._session.execute(stmt)).first() is not None

    async def _find_by_hash(self, content_hash: str) -> KnowledgeDocument | None:
        """Dedupe within the tenant; caller hides title/id when existing doc is private."""
        stmt = select(KnowledgeDocument).where(
            KnowledgeDocument.content_hash == content_hash,
            KnowledgeDocument.tenant_id == self._principal.tenant_id,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def _summary_for(self, document: KnowledgeDocument) -> DocumentSummary:
        chunk_count = (
            await self._session.execute(
                select(func.count(KnowledgeChunk.id)).where(
                    KnowledgeChunk.document_id == document.id
                )
            )
        ).scalar_one()
        return DocumentSummary(
            id=document.id,
            title=document.title,
            source=document.source,
            embedding_model=document.embedding_model,
            chunk_count=int(chunk_count),
            created_at=document.created_at,
            owner_id=document.owner_id,
            visibility=document.visibility,
            source_url=document.source_url,
            doc_type=document.doc_type,
            service=document.service,
            environment=document.environment,
            last_synced_at=document.last_synced_at,
            is_stale=self._is_stale(document),
        )

    def _is_postgres(self) -> bool:
        bind = self._session.get_bind()
        return bind is not None and bind.dialect.name == "postgresql"

    async def _embed_query(self, query: str) -> list[float]:
        embed_query_fn = getattr(self._embeddings, "embed_query", None)
        if callable(embed_query_fn):
            vec: list[float] = await embed_query_fn(query)
            return vec
        vectors = await self._embeddings.embed_texts([query])
        return vectors[0]

    async def _sync_pgvectors(self, document_id: str, vectors: list[list[float]]) -> None:
        if not vectors:
            return
        stmt = text(
            "UPDATE knowledge_chunks "
            "SET embedding_vec = CAST(:vec AS vector) "
            "WHERE document_id = :doc_id AND chunk_index = :idx"
        )
        rows = [
            {
                "vec": "[" + ",".join(f"{v:.8f}" for v in vector) + "]",
                "doc_id": document_id,
                "idx": idx,
            }
            for idx, vector in enumerate(vectors)
        ]
        await self._session.execute(stmt, rows)

    async def _postgres_hybrid_search(
        self,
        *,
        query: str,
        query_vector: list[float],
        top_k: int,
        min_score: float,
        document_ids: Sequence[str] | None,
        doc_type: str | None = None,
        service: str | None = None,
        environment: str | None = None,
    ) -> list[RetrievedChunk]:
        if document_ids is not None and len(document_ids) == 0:
            return []
        vec_literal = "[" + ",".join(f"{v:.8f}" for v in query_vector) + "]"
        dims = len(query_vector)
        doc_filter = "AND c.document_id IN :doc_ids" if document_ids is not None else ""
        meta_parts: list[str] = []
        if doc_type:
            meta_parts.append("AND d.doc_type = :doc_type")
        if service:
            meta_parts.append("AND d.service = :service")
        if environment:
            meta_parts.append("AND d.environment = :environment")
        meta_filter = " ".join(meta_parts)
        scope_filter = (
            "AND d.tenant_id = :tenant_id "
            "AND (d.owner_id = :user_id OR d.visibility = 'tenant' "
            "OR (d.visibility = 'shared' AND EXISTS ("
            "SELECT 1 FROM document_grants g "
            "WHERE g.document_id = d.id AND g.grantee_id = :user_id)))"
        )
        ann_limit = max(top_k * 10, 50)
        sql = text(
            f"""
            WITH candidates AS (
                SELECT
                    c.document_id,
                    d.title AS document_title,
                    c.chunk_index,
                    c.content,
                    c.embedding_vec,
                    c.search_tsv
                FROM knowledge_chunks c
                JOIN knowledge_documents d ON d.id = c.document_id
                WHERE 1=1 {scope_filter} {doc_filter} {meta_filter}
                ORDER BY
                    CASE
                        WHEN c.embedding_vec IS NOT NULL AND vector_dims(c.embedding_vec) = :dims
                        THEN c.embedding_vec <=> CAST(:q_vec AS vector)
                        ELSE 2.0
                    END ASC
                LIMIT :ann_limit
            ),
            scored AS (
                SELECT
                    document_id,
                    document_title,
                    chunk_index,
                    content,
                    CASE
                        WHEN embedding_vec IS NOT NULL AND vector_dims(embedding_vec) = :dims
                        THEN GREATEST(0.0, 1.0 - (embedding_vec <=> CAST(:q_vec AS vector)))
                        ELSE 0.0
                    END AS semantic_score,
                    LEAST(
                        1.0,
                        COALESCE(ts_rank_cd(search_tsv, plainto_tsquery('simple', :query)), 0.0)
                    ) AS lexical_score
                FROM candidates
            )
            SELECT
                document_id,
                document_title,
                chunk_index,
                content,
                semantic_score,
                lexical_score,
                ROUND((:sem_w * semantic_score + :lex_w * lexical_score)::numeric, 4) AS score
            FROM scored
            WHERE (:sem_w * semantic_score + :lex_w * lexical_score) >= :min_score
            ORDER BY score DESC
            LIMIT :top_k
            """
        )
        params: dict[str, object] = {
            "q_vec": vec_literal,
            "dims": dims,
            "query": query,
            "sem_w": scoring.SEMANTIC_WEIGHT,
            "lex_w": scoring.LEXICAL_WEIGHT,
            "min_score": min_score,
            "top_k": top_k,
            "ann_limit": ann_limit,
            "tenant_id": self._principal.tenant_id,
            "user_id": self._principal.user_id,
        }
        if document_ids is not None:
            sql = sql.bindparams(bindparam("doc_ids", expanding=True))
            params["doc_ids"] = list(document_ids)
        if doc_type:
            params["doc_type"] = doc_type
        if service:
            params["service"] = service
        if environment:
            params["environment"] = environment

        rows = (await self._session.execute(sql, params)).mappings().all()
        return [
            RetrievedChunk(
                document_id=str(row["document_id"]),
                document_title=str(row["document_title"]),
                chunk_index=int(row["chunk_index"]),
                content=str(row["content"]),
                semantic_score=round(float(row["semantic_score"]), 4),
                lexical_score=round(float(row["lexical_score"]), 4),
                score=float(row["score"]),
            )
            for row in rows
        ]
