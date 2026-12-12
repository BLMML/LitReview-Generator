<script setup lang="ts">
import { computed, ref } from 'vue'
import { api } from '../api/resources'
import { useAction } from '../composables/action'
import type { Dispute, EvidenceText, PaperAnalysis } from '../types/contracts'
import ErrorNotice from './ErrorNotice.vue'

const props = defineProps<{ dispute: Dispute; leftTitle: string; rightTitle: string }>()
const emit = defineEmits<{ evidence: [id: string] }>()
const action = useAction()
const pair = ref<[PaperAnalysis, PaperAnalysis] | null>(null)

async function load(event?: Event) {
  if (event && !(event.currentTarget as HTMLDetailsElement).open) return
  if (pair.value) return
  const { run_id, left_paper_id, right_paper_id } = props.dispute
  await action.perform(async () => {
    const [left, right] = await Promise.all([
      api.analysis(run_id, left_paper_id),
      api.analysis(run_id, right_paper_id),
    ])
    if (action.active()) pair.value = [left.data, right.data]
  })
}

const rows = computed(() => {
  if (!pair.value) return []
  const [left, right] = pair.value
  return [
    { label: '研究问题', sides: [[left.research_question], [right.research_question]] },
    { label: '研究对象', sides: [[left.research_object], [right.research_object]] },
    { label: '研究方法', sides: [left.methods, right.methods] },
    { label: '数据集', sides: [left.datasets, right.datasets] },
    { label: '评价指标', sides: [left.metrics, right.metrics] },
    { label: '争议涉及的主张', sides: [[props.dispute.left_claim], [props.dispute.right_claim]] },
  ].map((row) => ({
    ...row,
    sides: row.sides.map((items) =>
      (items ?? []).filter((item): item is EvidenceText => !!item?.value),
    ),
  }))
})
</script>

<template>
  <details class="dispute-matrix" @toggle="load">
    <summary>逐项核对研究条件</summary>
    <p v-if="action.pending.value" role="status">正在读取双方的研究要素…</p>
    <ErrorNotice :message="action.error.value" :request-id="action.requestId.value">
      <button type="button" class="quiet" @click="load()">重试读取</button>
    </ErrorNotice>
    <template v-if="pair">
      <p class="footnote">以下内容来自本次分析快照。研究时间和指标定义请回到证据核对。</p>
      <div class="matrix-scroll">
        <table>
          <thead>
            <tr>
              <th scope="col">比较维度</th>
              <th scope="col">{{ leftTitle }}</th>
              <th scope="col">{{ rightTitle }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in rows" :key="row.label">
              <th scope="row">{{ row.label }}</th>
              <td v-for="(items, side) in row.sides" :key="side">
                <div v-for="(item, index) in items" :key="index">
                  <p>{{ item.value }}</p>
                  <button
                    v-for="(id, number) in item.evidence_ids"
                    :key="id"
                    class="cite"
                    @click="emit('evidence', id)"
                  >
                    原文 {{ number + 1 }} ↗
                  </button>
                </div>
                <span v-if="!items.length" class="footnote">未提取</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </details>
</template>

<style scoped>
.dispute-matrix {
  margin-block: 16px;
}
summary {
  cursor: pointer;
}
.matrix-scroll {
  overflow-x: auto;
}
table {
  border-collapse: collapse;
  width: 100%;
  min-width: 420px;
}
th,
td {
  border: 1px solid var(--rule);
  padding: 8px;
  text-align: left;
  vertical-align: top;
}
th[scope='row'] {
  width: 7em;
}
td {
  width: 42%;
}
td p {
  margin: 0 0 4px;
}
</style>
