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
})
