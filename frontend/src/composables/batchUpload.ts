import { computed, getCurrentScope, markRaw, onScopeDispose, ref, watch } from 'vue'
import { ApiError, Submission, errorMessage } from '../api/client'
import { api } from '../api/resources'
import type { Paper } from '../types/contracts'

export type UploadState = 'queued' | 'uploading' | 'succeeded' | 'reused' | 'failed' | 'uncertain'
export interface UploadEntry {
  id: string
  file: File
  title: string
  state: UploadState
  message: string
  requestId: string
  validationError: string
  submission: Submission
}
interface Options {
  projectId: () => string | undefined
  isBusy: () => boolean
  onUploaded: (paper: Paper, reused: boolean) => void
  refresh: () => Promise<void>
}
export function useBatchUpload(options: Options) {
  const items = ref<UploadEntry[]>([])
  const running = ref(false)
  const refreshing = ref(false)
  const pauseRequested = ref(false)
  const error = ref('')
  const refreshError = ref('')
  let epoch = 0
  const uncertain = computed(() => items.value.some((item) => item.state === 'uncertain'))
  const retryable = computed(() =>
    items.value.some(
      (item) => item.state === 'uncertain' || (item.state === 'failed' && !item.validationError),
    ),
  )
  const queued = computed(() => items.value.filter((item) => item.state === 'queued').length)
  const summary = computed(() => {
    const count = (state: UploadState) => items.value.filter((item) => item.state === state).length
    return (
      '共 ' +
      items.value.length +
      ' 份：成功 ' +
      count('succeeded') +
      '，重复复用 ' +
      count('reused') +
      '，失败 ' +
      count('failed') +
      '，待确认 ' +
      count('uncertain') +
      '，等待 ' +
      count('queued')
    )
  })
  function select(files: File[]) {
    if (running.value || refreshing.value || uncertain.value || options.isBusy() || !files.length)
      return
    if (files.length > 30) {
      error.value = '每批最多选择 30 份 PDF，请减少后重新选择。'
      return
    }
    error.value = ''
    items.value = files.map((file) => {
      const validationError = !/\.pdf$/i.test(file.name)
        ? '请选择 PDF 文件'
        : file.size > 25 * 1024 * 1024
          ? '文件超过 25 MiB 上限'
          : ''
      return {
        id: crypto.randomUUID(),
        file,
        title: '',
        state: validationError ? 'failed' : 'queued',
        message: validationError,
        requestId: '',
        validationError,
        submission: markRaw(new Submission()),
      }
    })
  }
  function remove(id: string) {
    if (running.value || refreshing.value || uncertain.value) return
    items.value = items.value.filter((item) => item.id !== id)
  }
  function pause() {
    if (running.value) pauseRequested.value = true
  }
  async function refreshResults() {
    if (running.value || refreshing.value) return
    const ticket = epoch
    refreshing.value = true
    try {
      await options.refresh()
      if (ticket === epoch) refreshError.value = ''
    } catch (e) {
      if (ticket === epoch)
        refreshError.value = '项目列表读取失败，已上传结果保留。' + errorMessage(e)
    } finally {
      if (ticket === epoch) refreshing.value = false
    }
  }
  async function run(retry: boolean) {
    if (
      running.value ||
      refreshing.value ||
      refreshError.value ||
      options.isBusy() ||
      (!retry && uncertain.value)
    )
      return
    const projectId = options.projectId()
    if (!projectId) return
    const candidates = items.value.filter(
      (item) =>
        item.state === 'queued' ||
        (retry &&
          (item.state === 'uncertain' || (item.state === 'failed' && !item.validationError))),
    )
    if (!candidates.length) return
    const ticket = epoch
    const current = () => ticket === epoch && options.projectId() === projectId
    running.value = true
    pauseRequested.value = false
    error.value = ''
    try {
      for (const item of candidates) {
        if (!current()) break
        if (pauseRequested.value || options.isBusy()) {
          error.value = options.isBusy()
            ? '项目有进行中的任务，剩余上传已暂停；任务结束后可继续。'
            : '已暂停后续上传，已完成的结果保留。'
          break
        }
        item.state = 'uploading'
        item.message = ''
        item.requestId = ''
        const title = item.title
        try {
          const result = await item.submission.execute(
            JSON.stringify([
              projectId,
              item.file.name,
              item.file.size,
              item.file.lastModified,
              title,
            ]),
            (key) => api.upload(projectId, item.file, title, key),
          )
          if (!current()) break
          item.state = result.reused ? 'reused' : 'succeeded'
          options.onUploaded(result.data, result.reused)
        } catch (e) {
          if (!current()) break
          item.state = item.submission.pending ? 'uncertain' : 'failed'
          item.message = errorMessage(e)
          item.requestId = e instanceof ApiError ? e.requestId : ''
          if (item.state === 'uncertain') {
            error.value = '有文件结果待确认，后续上传已暂停。请重试失败项，确认后继续。'
            break
          }
          if (
            e instanceof ApiError &&
            ([401, 404].includes(e.status) || e.error.code === 'PROJECT_BUSY')
          ) {
            error.value = '项目暂不可上传，已暂停后续文件。请处理登录或任务状态后重试。'
            break
          }
        }
      }
    } finally {
      if (current()) {
        try {
          await options.refresh()
          if (current()) refreshError.value = ''
        } catch (e) {
          if (current()) refreshError.value = '项目列表读取失败，已上传结果保留。' + errorMessage(e)
        } finally {
          if (current()) running.value = false
        }
      }
    }
  }
  watch(
    options.projectId,
    () => {
      epoch++
      items.value = []
      running.value = false
      refreshing.value = false
      pauseRequested.value = false
      error.value = ''
      refreshError.value = ''
    },
    { flush: 'sync' },
  )
  if (getCurrentScope())
    onScopeDispose(() => {
      epoch++
    })
  return {
    items,
    running,
    refreshing,
    pauseRequested,
    error,
    refreshError,
    uncertain,
    retryable,
    queued,
    summary,
    select,
    remove,
    pause,
    refreshResults,
    start: () => run(false),
    retry: () => run(true),
  }
}
export type BatchUploadQueue = ReturnType<typeof useBatchUpload>
