import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { effectScope, ref } from 'vue'
import { api } from '../../src/api/resources'
import { ApiError } from '../../src/api/client'
import { useBatchUpload } from '../../src/composables/batchUpload'
import type { Paper } from '../../src/types/contracts'

vi.mock('../../src/api/resources', () => ({ api: { upload: vi.fn() } }))
const upload = vi.mocked(api.upload)
const scopes: ReturnType<typeof effectScope>[] = []
const pdf = (name: string) => new File(['%PDF-test'], name, { type: 'application/pdf' })
const result = (id: string, reused = false) => ({
  data: { id, title: id, project_id: 'p1' } as Paper,
  meta: { request_id: 'req_upload' },
  reused,
})
function failure(status: number, code = 'PDF_PARSE_FAILED') {
  return new ApiError(
    status,
    { code, message: code, details: {}, retryable: status === 0 },
    'req_failed',
  )
}
function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
}
function setup() {
  const scope = effectScope()
  scopes.push(scope)
  const projectId = ref<string | undefined>('p1')
  const busy = ref(false)
  const refresh = vi.fn().mockResolvedValue(undefined)
  const onUploaded = vi.fn()
  const queue = scope.run(() =>
    useBatchUpload({
      projectId: () => projectId.value,
      isBusy: () => busy.value,
      onUploaded,
      refresh,
    }),
  )!
  return { queue, scope, projectId, busy, refresh, onUploaded }
}
beforeEach(() => {
  vi.resetAllMocks()
})
afterEach(() => {
  scopes.splice(0).forEach((scope) => scope.stop())
})

it('uploads one file at a time, preserves per-file titles and ignores double starts', async () => {
  const { queue, refresh } = setup()
  const first = deferred<ReturnType<typeof result>>()
  upload.mockReturnValueOnce(first.promise).mockResolvedValueOnce(result('second'))
  queue.select([pdf('a.pdf'), pdf('b.pdf')])
  queue.items.value[1].title = '独立标题'
  const running = queue.start()
  await queue.start()
  expect(upload).toHaveBeenCalledTimes(1)
  expect(queue.items.value.map((item) => item.state)).toEqual(['uploading', 'queued'])
  first.resolve(result('first'))
  await running
  expect(upload.mock.calls.map((call) => call[2])).toEqual(['', '独立标题'])
  expect(upload.mock.calls[0][3]).not.toBe(upload.mock.calls[1][3])
  expect(queue.items.value.map((item) => item.state)).toEqual(['succeeded', 'succeeded'])
  expect(refresh).toHaveBeenCalledTimes(1)
})

it('keeps successes, continues after a rejected PDF, reports reuse and retries only the failure', async () => {
  const { queue, onUploaded } = setup()
  upload
    .mockResolvedValueOnce(result('a'))
    .mockRejectedValueOnce(failure(400))
    .mockResolvedValueOnce(result('c'))
    .mockResolvedValueOnce(result('a', true))
    .mockResolvedValueOnce(result('b'))
  queue.select(['a.pdf', 'broken.pdf', 'c.pdf', 'repeat.pdf'].map(pdf))
  await queue.start()
  expect(queue.items.value.map((item) => item.state)).toEqual([
    'succeeded',
    'failed',
    'succeeded',
    'reused',
  ])
  expect(queue.items.value[1].requestId).toBe('req_failed')
  await queue.retry()
  expect(upload.mock.calls.map((call) => call[1].name)).toEqual([
    'a.pdf',
    'broken.pdf',
    'c.pdf',
    'repeat.pdf',
    'broken.pdf',
  ])
  expect(onUploaded).toHaveBeenCalledTimes(4)
})

it('freezes an uncertain file and key, pauses later files and confirms it before continuing', async () => {
  const { queue } = setup()
  upload
    .mockRejectedValueOnce(failure(0, 'NETWORK_ERROR'))
    .mockResolvedValueOnce(result('a'))
    .mockResolvedValueOnce(result('b'))
  queue.select([pdf('a.pdf'), pdf('b.pdf')])
  await queue.start()
  const original = queue.items.value[0]
  expect(queue.uncertain.value).toBe(true)
  expect(upload).toHaveBeenCalledTimes(1)
  queue.select([pdf('wrong.pdf')])
  queue.remove(original.id)
  await queue.start()
  expect(queue.items.value[0].file).toBe(original.file)
  expect(upload).toHaveBeenCalledTimes(1)
  await queue.retry()
  expect(upload.mock.calls[1][3]).toBe(upload.mock.calls[0][3])
  expect(upload.mock.calls[1][1]).toBe(upload.mock.calls[0][1])
  expect(upload.mock.calls.map((call) => call[1].name)).toEqual(['a.pdf', 'a.pdf', 'b.pdf'])
  expect(queue.uncertain.value).toBe(false)
})

it('rejects invalid files locally without preventing valid PDFs from uploading', async () => {
  const { queue } = setup()
  const large = pdf('large.pdf')
  Object.defineProperty(large, 'size', { value: 25 * 1024 * 1024 + 1 })
  upload.mockResolvedValue(result('valid'))
  queue.select([pdf('wrong.txt'), large, pdf('valid.pdf')])
  await queue.start()
  expect(upload).toHaveBeenCalledTimes(1)
  expect(upload.mock.calls[0][1].name).toBe('valid.pdf')
  expect(queue.items.value[0].message).toContain('PDF')
  expect(queue.items.value[1].message).toContain('25 MiB')
  await queue.retry()
  expect(upload).toHaveBeenCalledTimes(1)
})

it('accepts the exact 25 MiB boundary and rejects selecting more than thirty files', async () => {
  const { queue } = setup()
  queue.select(Array.from({ length: 31 }, (_, i) => pdf(i + '.pdf')))
  expect(queue.items.value).toHaveLength(0)
  expect(queue.error.value).toContain('30')
  const boundary = pdf('boundary.pdf')
  Object.defineProperty(boundary, 'size', { value: 25 * 1024 * 1024 })
  queue.select([boundary])
  upload.mockResolvedValue(result('boundary'))
  await queue.start()
  expect(upload).toHaveBeenCalledTimes(1)
})

it('honors a server capacity rejection while allowing later duplicate reuse', async () => {
  const { queue } = setup()
  upload
    .mockRejectedValueOnce(failure(422, 'PAPER_LIMIT_EXCEEDED'))
    .mockResolvedValueOnce(result('existing', true))
  queue.select([pdf('new.pdf'), pdf('existing.pdf')])
  await queue.start()
  expect(queue.items.value.map((item) => item.state)).toEqual(['failed', 'reused'])
})

it('waits for the current upload before pausing, then continues without resending it', async () => {
  const { queue } = setup()
  const first = deferred<ReturnType<typeof result>>()
  upload.mockReturnValueOnce(first.promise).mockResolvedValueOnce(result('b'))
  queue.select([pdf('a.pdf'), pdf('b.pdf')])
  const running = queue.start()
  queue.pause()
  first.resolve(result('a'))
  await running
  expect(upload).toHaveBeenCalledTimes(1)
  expect(queue.items.value[1].state).toBe('queued')
  await queue.start()
  expect(upload.mock.calls.map((call) => call[1].name)).toEqual(['a.pdf', 'b.pdf'])
})

it('does not resend confirmed uploads when the final project refresh fails', async () => {
  const { queue, refresh } = setup()
  upload.mockResolvedValue(result('a'))
  refresh.mockRejectedValueOnce(new Error('offline')).mockResolvedValue(undefined)
  queue.select([pdf('a.pdf')])
  await queue.start()
  expect(queue.items.value[0].state).toBe('succeeded')
  expect(queue.refreshError.value).toContain('已上传结果保留')
  await queue.refreshResults()
  expect(queue.refreshError.value).toBe('')
  expect(upload).toHaveBeenCalledTimes(1)
})

it.each([
  [401, 'AUTH_REQUIRED'],
  [404, 'NOT_FOUND'],
  [409, 'PROJECT_BUSY'],
] as const)('pauses later files after %s / %s', async (status, code) => {
  const { queue } = setup()
  upload.mockRejectedValueOnce(failure(status, code))
  queue.select([pdf('a.pdf'), pdf('b.pdf')])
  await queue.start()
  expect(upload).toHaveBeenCalledTimes(1)
  expect(queue.items.value[1].state).toBe('queued')
})

it('cannot start while a project task is active', async () => {
  const { queue, busy } = setup()
  queue.select([pdf('a.pdf')])
  busy.value = true
  await queue.start()
  expect(upload).not.toHaveBeenCalled()
  expect(queue.items.value[0].state).toBe('queued')
})

it('drops the old queue and does not write results into a different project', async () => {
  const { queue, projectId, onUploaded, refresh } = setup()
  const first = deferred<ReturnType<typeof result>>()
  upload.mockReturnValueOnce(first.promise)
  queue.select([pdf('a.pdf'), pdf('b.pdf')])
  const running = queue.start()
  projectId.value = 'p2'
  first.resolve(result('old'))
  await running
  expect(queue.items.value).toHaveLength(0)
  expect(upload).toHaveBeenCalledTimes(1)
  expect(onUploaded).not.toHaveBeenCalled()
  expect(refresh).not.toHaveBeenCalled()
})

it('stops the remaining queue when its page is disposed', async () => {
  const { queue, scope, onUploaded, refresh } = setup()
  const first = deferred<ReturnType<typeof result>>()
  upload.mockReturnValueOnce(first.promise)
  queue.select([pdf('a.pdf'), pdf('b.pdf')])
  const running = queue.start()
  scope.stop()
  first.resolve(result('a'))
  await running
  expect(upload).toHaveBeenCalledTimes(1)
  expect(onUploaded).not.toHaveBeenCalled()
  expect(refresh).not.toHaveBeenCalled()
})
