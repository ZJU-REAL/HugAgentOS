import { useState } from 'react';
import type { IndexingConfig } from '../../api';
import type { IndexingConfigValues } from './IndexingConfigFields';

/** 分块设置的表单值，以及提交给后端的写法。 */
export function useIndexingConfig() {
  const [chunkMethod, setChunkMethod] = useState('structured');
  const [parentChildIndexing, setParentChildIndexing] = useState(true);
  const [parentChunkSize, setParentChunkSize] = useState(1024);
  const [childChunkSize, setChildChunkSize] = useState(128);
  const [overlapTokens, setOverlapTokens] = useState(20);
  const [autoKeywordsCount, setAutoKeywordsCount] = useState(0);
  const [autoQuestionsCount, setAutoQuestionsCount] = useState(0);
  const [separators, setSeparators] = useState('');
  const [childSeparators, setChildSeparators] = useState('');
  const parents = parseSeparators(separators);
  const children = parentChildIndexing ? parseSeparators(childSeparators) : [];
  const config: IndexingConfig = {
    parent_chunk_size: parentChunkSize, child_chunk_size: childChunkSize, overlap_tokens: overlapTokens, parent_child_indexing: parentChildIndexing,
    auto_keywords_count: autoKeywordsCount, auto_questions_count: autoQuestionsCount,
    ...(parents.length ? { separators: parents } : {}), ...(children.length ? { child_separators: children } : {}),
  };
  const fields: IndexingConfigValues = {
    chunkMethod, setChunkMethod, parentChildIndexing, setParentChildIndexing, parentChunkSize, setParentChunkSize, childChunkSize, setChildChunkSize,
    overlapTokens, setOverlapTokens, autoKeywordsCount, setAutoKeywordsCount, autoQuestionsCount, setAutoQuestionsCount,
    separators, setSeparators, childSeparators, setChildSeparators,
  };
  return { fields, config, chunkMethod };
}

function parseSeparators(raw: string): string[] {
  return raw
    .split('\n')
    .map((s) => s.trim())
    .filter((s) => s.length > 0);
}
