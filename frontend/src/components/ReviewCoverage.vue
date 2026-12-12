<script setup lang="ts">
import { computed, ref } from 'vue'
import { api } from '../api/resources'
import { useAction } from '../composables/action'
import type { ReviewCoverage } from '../types/contracts'
import ErrorNotice from './ErrorNotice.vue'

const props = defineProps<{
  reviewId: string
  revisionId: string
  revision: number
  dirty: boolean
}>()
const action = useAction()
const coverage = ref<ReviewCoverage | null>(null)
const quoted = computed(
  () => coverage.value?.papers.filter((paper) => paper.cited_blocks > 0).length ?? 0,
)
const parsed = computed(() => coverage.value?.papers.filter((paper) => paper.parsed).length ?? 0)

async function load(event?: Event) {
  if (event && !(event.currentTarget as HTMLDetailsElement).open) return
  if (coverage.value) return
  await action.perform(
    () => api.reviewCoverage(props.reviewId, props.revisionId),
    (response) => {
      coverage.value = response.data
    },
  )
}
</script>

<template>
  <details class="panel" @toggle="load">
    <summary>正文 v{{ revision }} 引用覆盖</summary>
    <p v-if="dirty" class="footnote">当前统计对应已保存版本。修改保存后可查看新版本。</p>
    <p v-if="action.pending.value" role="status">正在统计引用…</p>
    <ErrorNotice :message="action.error.value" :request-id="action.requestId.value">
      <button type="button" class="quiet" @click="load()">重试统计</button>
    </ErrorNotice>
    <template v-if="coverage">
      <p>
        纳入 {{ coverage.papers.length }} 篇，已解析 {{ parsed }} 篇，正文引用 {{ quoted }} 篇。
        可回看的证据片段 {{ coverage.evidence_count }} 条。
      </p>
      <p v-if="coverage.unresolved_evidence_count" class="notice warning">
        {{ coverage.unresolved_evidence_count }} 条引用在本次分析快照中无法定位。
      </p>
      <ul class="coverage-list">
        <li v-for="paper in coverage.papers" :key="paper.paper_id">
          <strong>{{ paper.title }}</strong>
          <span v-if="paper.cited_blocks"> · {{ paper.cited_blocks }} 块正文引用</span>
          <span v-else-if="paper.parsed"> · 正文未引用</span>
          <span v-else> · 暂无解析产物</span>
        </li>
      </ul>
      <p class="footnote">引文是否支持论述，仍需对照原文核验。</p>
    </template>
  </details>
</template>

<style scoped>
summary {
  cursor: pointer;
}
.coverage-list {
  padding-inline-start: 1.3rem;
  overflow-wrap: anywhere;
}
</style>
