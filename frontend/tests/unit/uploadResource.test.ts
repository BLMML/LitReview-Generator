import { afterEach, expect, it, vi } from 'vitest'
import { api } from '../../src/api/resources'
import { clearCsrf } from '../../src/api/client'
afterEach(() => {
  clearCsrf()
  vi.unstubAllGlobals()
})
it.each([true, false])(
  'preserves the server reuse result (%s) without changing the multipart contract',
  async (reused) => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ data: { csrf_token: 'token' } })))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ data: { id: 'paper' }, meta: { request_id: 'req_upload' } }),
          { status: 201, headers: { 'X-Resource-Reused': String(reused) } },
        ),
      )
    vi.stubGlobal('fetch', fetcher)
    const file = new File(['%PDF'], 'paper.pdf', { type: 'application/pdf' })
    const response = await api.upload('project', file, '', 'stable-key')
    expect(response.reused).toBe(reused)
    expect(response.data.id).toBe('paper')
    const [path, options] = fetcher.mock.calls[1]
    expect(path).toBe('/api/v1/projects/project/papers/upload')
    expect((options.body as FormData).getAll('file')).toHaveLength(1)
    expect((options.body as FormData).has('title')).toBe(false)
    expect(options.headers['Idempotency-Key']).toBe('stable-key')
    expect(options.headers['Content-Type']).toBeUndefined()
  },
)
