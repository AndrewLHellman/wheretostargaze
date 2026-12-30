import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, fireEvent, cleanup } from '@testing-library/react'
import SettingsMenu from './SettingsMenu'
import { UserLocationProvider } from './UserLocationProvider'

describe('SettingsMenu keyboard location controls', () => {
  const originalGeolocation = navigator.geolocation

  beforeEach(() => {
    localStorage.clear()
    Object.defineProperty(navigator, 'geolocation', {
      configurable: true,
      value: undefined,
    })
  })

  afterEach(() => {
    cleanup()
    localStorage.clear()
    Object.defineProperty(navigator, 'geolocation', {
      configurable: true,
      value: originalGeolocation,
    })
  })

  it('validates coordinates and enables Submit once valid coordinates are applied', () => {
    const onResponse = vi.fn()
    const { getByLabelText, getByRole, queryByRole } = render(
      <UserLocationProvider>
        <SettingsMenu sidebar onResponse={onResponse} />
      </UserLocationProvider>,
    )

    const submitButton = getByRole('button', { name: 'Submit' }) as HTMLButtonElement
    expect(submitButton.disabled).toBe(true)

    const latInput = getByLabelText('Latitude') as HTMLInputElement
    const lngInput = getByLabelText('Longitude') as HTMLInputElement
    const setLocationBtn = getByRole('button', { name: 'Set location' })

    // Out-of-range latitude shows alert and keeps Submit disabled
    fireEvent.change(latInput, { target: { value: '95' } })
    fireEvent.change(lngInput, { target: { value: '-92.3288' } })
    fireEvent.click(setLocationBtn)
    expect(getByRole('alert').textContent).toContain('Latitude must be a number between -90 and 90')
    expect(submitButton.disabled).toBe(true)

    // Out-of-range longitude shows alert and keeps Submit disabled
    fireEvent.change(latInput, { target: { value: '38.9452' } })
    fireEvent.change(lngInput, { target: { value: '200' } })
    fireEvent.click(setLocationBtn)
    expect(getByRole('alert').textContent).toContain('Longitude must be a number between -180 and 180')
    expect(submitButton.disabled).toBe(true)

    // Valid coordinates clear error and enable Submit immediately
    fireEvent.change(lngInput, { target: { value: '-92.3288' } })
    fireEvent.click(setLocationBtn)
    expect(queryByRole('alert')).toBeNull()
    expect(submitButton.disabled).toBe(false)
  })
})
