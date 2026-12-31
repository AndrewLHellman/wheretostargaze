import React from 'react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, fireEvent, cleanup, waitFor } from '@testing-library/react'
import NewSpotForm from './NewSpotForm'
import { UserLocationProvider } from './UserLocationProvider'

describe('NewSpotForm', () => {
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('renders inline SVG spinner, disables button during submit, and preserves flex class spacing', async () => {
    let resolveFetch!: (value: Response) => void
    const fetchMock = vi.fn(
      () =>
        new Promise<Response>(resolve => {
          resolveFetch = resolve
        }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const { getByRole, getByPlaceholderText, container } = render(
      <UserLocationProvider>
        <NewSpotForm />
      </UserLocationProvider>,
    )

    const button = getByRole('button', { name: 'Add' }) as HTMLButtonElement
    expect(button.disabled).toBe(false)
    expect(button.className).toContain(' flex items-center justify-center gap-2')
    expect(container.querySelector('svg')).toBeNull()

    fireEvent.change(getByPlaceholderText('Name a spot...'), { target: { value: 'Dark Sky Ridge' } })
    fireEvent.submit(button.closest('form')!)

    expect(button.disabled).toBe(true)
    expect(button.className).toContain('cursor-wait flex items-center justify-center gap-2')
    const spinnerSvg = button.querySelector('svg')
    expect(spinnerSvg).not.toBeNull()
    expect(spinnerSvg?.getAttribute('class')).toContain('animate-spin')

    resolveFetch(new Response('{}', { status: 200 }))
    await waitFor(() => {
      expect(button.disabled).toBe(false)
    })
    expect(button.querySelector('svg')).toBeNull()
  })

  it('sends Authorization header when NEXT_PUBLIC_CUSTOM_SPOT_TOKEN is set and clears input on 201', async () => {
    const originalToken = process.env.NEXT_PUBLIC_CUSTOM_SPOT_TOKEN
    process.env.NEXT_PUBLIC_CUSTOM_SPOT_TOKEN = 'secret-write-token'
    try {
      const fetchMock = vi.fn<(input: string | URL | Request, init?: RequestInit) => Promise<Response>>(() =>
        Promise.resolve(new Response('{"name":"Star Ridge","lat":38.9,"lon":-92.3}', { status: 201 })),
      )
      vi.stubGlobal('fetch', fetchMock)

      const { getByRole, getByPlaceholderText } = render(
        <UserLocationProvider>
          <NewSpotForm />
        </UserLocationProvider>,
      )

      const input = getByPlaceholderText('Name a spot...') as HTMLInputElement
      fireEvent.change(input, { target: { value: '  Star Ridge  ' } })
      fireEvent.submit(getByRole('button', { name: 'Add' }).closest('form')!)

      await waitFor(() => {
        expect(fetchMock).toHaveBeenCalledTimes(1)
        expect(input.value).toBe('')
      })

      const [, init] = fetchMock.mock.calls[0]
      expect((init?.headers as Record<string, string>)['Authorization']).toBe('Bearer secret-write-token')
      expect(JSON.parse(init?.body as string).name).toBe('Star Ridge')
    } finally {
      if (originalToken === undefined) {
        delete process.env.NEXT_PUBLIC_CUSTOM_SPOT_TOKEN
      } else {
        process.env.NEXT_PUBLIC_CUSTOM_SPOT_TOKEN = originalToken
      }
    }
  })

  it('displays an error alert and preserves input on 401 and 422 responses', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response('{"detail":"Authentication required"}', { status: 401 }))
      .mockResolvedValueOnce(new Response('{"detail":"Validation error"}', { status: 422 }))
    vi.stubGlobal('fetch', fetchMock)

    const { getByRole, getByPlaceholderText } = render(
      <UserLocationProvider>
        <NewSpotForm />
      </UserLocationProvider>,
    )

    const input = getByPlaceholderText('Name a spot...') as HTMLInputElement
    fireEvent.change(input, { target: { value: 'Dark Sky Overlook' } })
    fireEvent.submit(getByRole('button', { name: 'Add' }).closest('form')!)

    await waitFor(() => {
      expect(getByRole('alert').textContent).toContain('Authorization required')
    })
    expect(input.value).toBe('Dark Sky Overlook')

    fireEvent.submit(getByRole('button', { name: 'Add' }).closest('form')!)
    await waitFor(() => {
      expect(getByRole('alert').textContent).toContain('valid spot name')
    })
    expect(input.value).toBe('Dark Sky Overlook')
  })
})
