from __future__ import annotations
import math
from typing import Callable, Optional
from features.knowledge import parser_chunks, parser_tokens, parser_types
from features.knowledge.constants import RECURSIVE_SEPARATORS

def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two vectors (pure Python)."""
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)

def build_embedding_semantic_chunks(
    paragraphs: list[dict],
    parent_size: int,
    child_size: int,
    overlap: int,
    embed_fn: Optional[Callable[[list[str]], list[list[float]]]] = None,
    separators: Optional[list[str]] = None,
) -> list[parser_types.ParentChunk]:
    """Semantic chunking based on embedding similarity between adjacent blocks."""
    if embed_fn is None:
        return parser_chunks.build_structured_chunks(paragraphs, parent_size, child_size, overlap)
    MIN_BLOCK_TOKENS = 50
    blocks: list[str] = []
    current_block = ""
    current_tokens = 0
    for para in paragraphs:
        text = para["text"]
        tokens = parser_tokens.count_tokens(text)
        if current_block and current_tokens + tokens > MIN_BLOCK_TOKENS:
            blocks.append(current_block)
            current_block = text
            current_tokens = tokens
        else:
            current_block = (current_block + "\n" + text) if current_block else text
            current_tokens += tokens
    if current_block:
        blocks.append(current_block)
    if len(blocks) <= 1:
        return parser_chunks.build_structured_chunks(paragraphs, parent_size, child_size, overlap)
    embeddings = embed_fn(blocks)
    similarities = [cosine_similarity(a, b) for a, b in zip(embeddings, embeddings[1:])]
    if not similarities:
        return parser_chunks.build_structured_chunks(paragraphs, parent_size, child_size, overlap)
    sorted_sims = sorted(similarities)
    p25_idx = max(0, len(sorted_sims) // 4 - 1)
    p25_threshold = sorted_sims[p25_idx]
    breakpoints: set[int] = set()
    for i, sim in enumerate(similarities):
        is_local_min = not (
            (i > 0 and sim >= similarities[i - 1])
            or (i < len(similarities) - 1 and sim >= similarities[i + 1])
        )
        if sim <= p25_threshold or (is_local_min and sim < p25_threshold * 1.2):
            breakpoints.add(i)
    result: list[parser_types.ParentChunk] = []
    segment_start = 0
    for bp in [*sorted(breakpoints), len(blocks) - 1]:
        parent_text = "\n".join(blocks[segment_start:bp + 1]).strip()
        segment_start = bp + 1
        if not parent_text:
            continue
        segments = [parent_text]
        if parser_tokens.count_tokens(parent_text) > parent_size * 1.5:
            segments = parser_chunks.recursive_split(parent_text, separators or RECURSIVE_SEPARATORS, parent_size)
        for segment in map(str.strip, segments):
            if segment:
                result.append(parser_chunks.make_parent_chunk(segment, parser_chunks.split_into_children(segment, child_size, overlap)))
    return result
