<script setup lang="ts">
import { computed, ref } from 'vue'
import type { BatchUploadQueue, UploadState } from '../composables/batchUpload'

const props = defineProps<{
  disabled: boolean
  pending: boolean
  paperCount: number
  queue: BatchUploadQueue
}>()
const emit = defineEmits<{ import: [ids: string[]] }>()
const {
  items,
  running,
  refreshing,
  pauseRequested,
  error: uploadError,
  refreshError,
  uncertain,
  retryable,
  queued,
  summary,
} = props.queue
const ids = ref('')
const error = ref('')
const locked = computed(() => props.disabled || props.pending || running.value || refreshing.value)
const selectionLocked = computed(() => locked.value || uncertain.value)
const statuses: Record<UploadState, string> = {
  queued: '等待上传',
  uploading: '上传中',
  succeeded: '上传成功',
  reused: '重复文件，已复用',
  failed: '上传失败',
  uncertain: '结果待确认',
}
function select(event: Event) {
  const input = event.target as HTMLInputElement
  props.queue.select(Array.from(input.files ?? []))
  input.value = ''
}
function importIds() {
  const list = ids.value.split(/[\s,，;；]+/).filter(Boolean)
  error.value = ''
  if (list.length < 1 || list.length > 10) {
    error.value = '每批请输入 1—10 个 arXiv ID'
    return
  }
  emit('import', list)
}
</script>
<template>
  <section class="panel upload-panel">
    <div class="section-heading">
      <h2>收集论文</h2>
      <span class="mono">INPUT / PDF + arXiv</span>
    </div>
    <p class="footnote">每份 PDF ≤ 25 MiB / 50 页；每批最多选择 30 份，项目最多 30 篇。</p>
    <p v-if="error" class="notice danger" role="alert">{{ error }}</p>
    <div class="upload-grid">
      <div>
        <label for="pdf-file">本地 PDF（可多选）</label>
        <input
          id="pdf-file"
          type="file"
          accept="application/pdf,.pdf"
          multiple
          :disabled="selectionLocked"
          @change="select"
        />
        <p class="footnote">按住 Ctrl 或 Shift 可选择多份文件。留空标题时分别使用各自文件名。</p>
        <div class="actions upload-actions">
          <button
            type="button"
            :disabled="locked || uncertain || !!refreshError || !queued"
            @click="queue.start"
          >
            {{ running ? '正在上传…' : items.length === 1 ? '上传论文 ↑' : '批量上传论文 ↑' }}
          </button>
          <button
            v-if="retryable"
            type="button"
            class="quiet"
            :disabled="locked || !!refreshError"
            @click="queue.retry"
          >
            {{ queued ? '重试失败项并继续' : '重试失败项' }}
          </button>
          <button
            v-if="running"
            type="button"
            class="quiet"
            :disabled="pauseRequested"
            @click="queue.pause"
          >
            {{ pauseRequested ? '当前文件结束后暂停' : '暂停后续上传' }}
          </button>
        </div>
        <p v-if="items.length" class="footnote">
          当前项目 {{ paperCount }} / 30 篇，最多还可新增 {{ Math.max(0, 30 - paperCount) }} 篇；
          重复文件由服务端识别，不重复占用名额。
        </p>
        <p v-if="uploadError" class="notice warning" role="alert">{{ uploadError }}</p>
        <p v-if="refreshError" class="notice warning" role="alert">
          {{ refreshError }}
          <button type="button" class="quiet" :disabled="locked" @click="queue.refreshResults">
            重新读取项目
          </button>
        </p>
        <div v-if="items.length" class="upload-queue">
          <p class="footnote" role="status" aria-live="polite">{{ summary }}</p>
          <ol aria-label="待上传论文">
            <li
              v-for="(item, index) in items"
              :key="item.id"
              class="upload-entry"
              :data-state="item.state"
            >
              <div class="upload-entry-heading">
                <strong class="upload-filename">{{ index + 1 }}. {{ item.file.name }}</strong>
                <span class="stamp">{{ statuses[item.state] }}</span>
              </div>
              <template v-if="!['succeeded', 'reused'].includes(item.state)">
                <label :for="'upload-title-' + item.id">论文标题（可选）</label>
                <input
                  :id="'upload-title-' + item.id"
                  v-model="item.title"
                  maxlength="500"
                  :disabled="selectionLocked"
                  placeholder="留空则使用文件名"
                />
              </template>
              <p v-if="item.message" class="upload-item-error">{{ item.message }}</p>
              <p v-if="item.requestId" class="footnote">请求编号：{{ item.requestId }}</p>
              <button
                type="button"
                class="quiet"
                :disabled="selectionLocked"
                :aria-label="'移出上传列表：' + item.file.name"
                @click="queue.remove(item.id)"
              >
                移出列表
              </button>
            </li>
          </ol>

          <p class="footnote">
            上传完成后再开始分析。移出列表不会删除已入库论文；刷新或离开页面后，未上传的文件需重新选择。
          </p>
        </div>
      </div>
      <form @submit.prevent="importIds">
        <label for="arxiv-ids">arXiv ID</label>
        <textarea
          id="arxiv-ids"
          v-model="ids"
          :disabled="selectionLocked || !!refreshError"
          rows="3"
          placeholder="例如 2401.12345v2，一行一个"
        ></textarea>
        <p class="footnote">可一次导入 1—10 篇；结果会逐项保留在历史记录。</p>
        <button :disabled="selectionLocked || !!refreshError || !ids.trim()">导入 arXiv →</button>
      </form>
    </div>
  </section>
</template>
<style scoped>
.upload-grid > form {
  border-left: 1px dashed var(--rule);
  padding-left: 26px;
}
@media (max-width: 680px) {
  .upload-grid > form {
    border-left: 0;
    border-top: 1px dashed var(--rule);
    padding: 24px 0 0;
  }
}
.upload-grid > * {
  min-width: 0;
}
.upload-queue ol {
  padding: 0;
  list-style: none;
}
.upload-entry {
  border-top: 1px solid var(--line, #cfc6b8);
  padding: 1rem 0;
}
.upload-entry-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.6rem;
  margin-bottom: 0.7rem;
}
.upload-filename,
.upload-item-error {
  overflow-wrap: anywhere;
  min-width: 0;
}
.upload-item-error {
  color: var(--danger, #9d3025);
}
.upload-actions {
  flex-wrap: wrap;
}
.upload-entry[data-state='failed'],
.upload-entry[data-state='uncertain'] {
  border-left: 3px solid #9d3025;
  padding-left: 0.7rem;
}
.upload-entry[data-state='succeeded'],
.upload-entry[data-state='reused'] {
  border-left: 3px solid #45644a;
  padding-left: 0.7rem;
}
</style>
