<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { errorMessage } from '../api/client'
import { api } from '../api/resources'
import type { ArxivSearch, ArxivSearchResult, Paper } from '../types/contracts'

const props = defineProps<{
  projectId: string
  question: string
  papers: Paper[]
  disabled: boolean
}>()
const emit = defineEmits<{ import: [ids: string[], searchId: string] }>()
const terms = ref('')
const category = ref('')
const yearFrom = ref<number | ''>('')
const yearTo = ref<number | ''>('')
const result = ref<ArxivSearchResult | null>(null)
const selected = ref<string[]>([])
const error = ref('')
const busy = ref(false)
let controller: AbortController | undefined
const workId = (id: string) => id.replace(/v\d+$/, '')
const imported = computed(
  () =>
    new Set(
      props.papers
        .filter((p) => p.source === 'arxiv' && p.source_id)
        .map((p) => workId(p.source_id!)),
    ),
)
const selectedIds = computed(() => selected.value.filter((id) => !imported.value.has(workId(id))))
const limit = computed(() => Math.min(10, Math.max(0, 30 - props.papers.length)))

onBeforeUnmount(() => controller?.abort())

async function search() {
  if (busy.value || props.disabled) return
  const keywords = [
    ...new Set(
      terms.value
        .split(/[;；\n]+/)
        .map((term) => term.trim())
        .filter(Boolean),
    ),
  ]
  if (keywords.length < 1 || keywords.length > 5 || keywords.some((term) => term.length > 120)) {
    error.value = '请输入 1—5 组关键词，每组最多 120 个字符。'
    return
  }
  const criteria: ArxivSearch = { terms: keywords }
  if (category.value.trim()) criteria.category = category.value.trim()
  if (yearFrom.value !== '') criteria.year_from = yearFrom.value
  if (yearTo.value !== '') criteria.year_to = yearTo.value
  controller = new AbortController()
  const { signal } = controller
  error.value = ''
  busy.value = true
  result.value = null
  selected.value = []
  try {
    const response = await api.searchArxiv(props.projectId, criteria, signal)
    if (!signal.aborted) result.value = response.data
  } catch (failure) {
    if (!signal.aborted) error.value = errorMessage(failure)
  } finally {
    busy.value = false
  }
}

function importSelected() {
  if (
    !result.value ||
    props.disabled ||
    !selectedIds.value.length ||
    selectedIds.value.length > limit.value
  )
    return
  emit('import', selectedIds.value, result.value.id)
}
</script>

<template>
  <details class="panel literature-search">
    <summary>查找新论文 · arXiv</summary>
    <p class="footnote">仅提交下方检索词。英文短关键词通常更容易匹配该数据源。</p>
    <form @submit.prevent="search">
      <label for="literature-terms">检索词（同义表达用分号分隔）</label>
      <textarea id="literature-terms" v-model="terms" rows="2" maxlength="604" required />
      <button
        type="button"
        class="quiet"
        :disabled="busy || disabled || !question"
        @click="terms = question"
      >
        使用项目研究问题
      </button>
      <div class="search-filters">
        <div>
          <label for="literature-category">arXiv 学科代码</label>
          <input
            id="literature-category"
            v-model="category"
            placeholder="例如 cs.CL"
            maxlength="25"
          />
        </div>
        <div>
          <label for="literature-year-from">起始年份</label>
          <input
            id="literature-year-from"
            v-model.number="yearFrom"
            type="number"
            min="1991"
            max="9999"
          />
        </div>
        <div>
          <label for="literature-year-to">结束年份</label>
          <input
            id="literature-year-to"
            v-model.number="yearTo"
            type="number"
            min="1991"
            max="9999"
          />
        </div>
      </div>
      <button :disabled="busy || disabled">{{ busy ? '正在检索…' : '检索 arXiv →' }}</button>
    </form>
    <p v-if="error" class="notice danger" role="alert">{{ error }}</p>
    <template v-if="result">
      <p role="status">
        {{ result.criteria.terms.join('；') }} · {{ result.candidates.length }} 篇候选
      </p>
      <p v-if="!result.candidates.length" class="footnote">
        可缩短检索词、放宽筛选条件或上传已取得的 PDF。
      </p>
      <ol v-else class="literature-candidates">
        <li v-for="paper in result.candidates" :key="paper.source_id">
          <a :href="paper.source_url" target="_blank" rel="noopener noreferrer">{{
            paper.title
          }}</a>
          <p class="footnote">
            {{ paper.authors.join('、') || '作者未记录' }} · {{ paper.year ?? '年份未知' }} ·
            {{ paper.source_id }}
          </p>
          <details v-if="paper.summary">
            <summary>摘要</summary>
            <p>{{ paper.summary }}</p>
          </details>
          <p v-if="imported.has(workId(paper.source_id))" class="footnote">项目中已有这篇论文。</p>
          <p v-else-if="!paper.has_pdf_link" class="footnote">
            题录未提供 PDF，取得全文后可手动上传。
          </p>
          <label v-else class="check">
            <input
              v-model="selected"
              type="checkbox"
              :value="paper.source_id"
              :disabled="
                disabled || (selectedIds.length >= limit && !selected.includes(paper.source_id))
              "
            />
            选择导入 <span class="sr-only">{{ paper.title }}</span>
          </label>
        </li>
      </ol>
      <p v-if="limit === 0" class="footnote">项目已满，移除不需要的论文后可导入。</p>
      <p v-else-if="selectedIds.length" class="footnote">
        已选 {{ selectedIds.length }} / {{ limit }} 篇，下载结果见历史记录。
      </p>
      <button
        v-if="result.candidates.length"
        :disabled="disabled || !selectedIds.length || selectedIds.length > limit"
        @click="importSelected"
      >
        导入选中文献 →
      </button>
    </template>
  </details>
</template>

<style scoped>
summary {
  cursor: pointer;
}
.search-filters {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(125px, 1fr));
  gap: 12px;
  margin: 12px 0;
}
.literature-candidates {
  padding-inline-start: 1.4rem;
}
.literature-candidates li {
  padding: 14px 0;
  border-bottom: 1px solid var(--rule);
  overflow-wrap: anywhere;
}
</style>
