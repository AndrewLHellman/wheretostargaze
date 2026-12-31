import Spinner from './Spinner'
import { FormEvent, useState } from 'react'
import { useSharedUserLocation } from './UserLocationProvider'

const btnBase =
  'px-4 py-2 rounded text-sm font-medium transition-all ' +
  'hover:brightness-110 active:scale-[0.98] focus:outline-none focus:ring-2 focus:ring-purple-500/60'

const NewSpotForm: React.FC = () => {
  const [name, setName] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const { location: userLocation } = useSharedUserLocation()

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault()
    setLoading(true)
    setError(null)
    try {
      const headers: Record<string, string> = {
        'Content-Type': 'application/json',
      }
      const token = process.env.NEXT_PUBLIC_CUSTOM_SPOT_TOKEN?.trim()
      if (token) {
        headers['Authorization'] = `Bearer ${token}`
      }

      const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL}/api/spots/custom`, {
        method: 'POST',
        headers,
        body: JSON.stringify({
          lat: userLocation?.lat,
          lon: userLocation?.lng,
          name: name.trim(),
        }),
      })

      if (!response.ok) {
        if (response.status === 401 || response.status === 403) {
          setError('Authorization required to add custom spots.')
        } else if (response.status === 422) {
          setError('Please enter a valid spot name (1–100 characters) and location.')
        } else if (response.status === 429) {
          setError('Too many requests. Please wait a moment and try again.')
        } else if (response.status === 409) {
          setError('Custom spot storage limit has been reached.')
        } else {
          setError('Failed to add custom spot.')
        }
        return
      }

      setName('')
    } catch (err) {
      console.error('Failed to add custom spot:', err)
      setError('Failed to add custom spot. Please try again.')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className='space-y-1'>
      <form className='flex justify-between items-center gap-2' onSubmit={handleSubmit}>
        <input
          type='text'
          value={name}
          maxLength={100}
          placeholder='Name a spot...'
          className='
        w-full
        px-3 py-1
        text-white
        bg-gray-900
        border border-gray-600
        rounded-md
        focus:border-gray-400 focus:ring-1 focus:ring-gray-400
        placeholder-gray-500
        outline-none
        transition
        duration-150
        ease-in-out
      '
          onChange={e => {
            setName(e.target.value)
            if (error) setError(null)
          }}
        />

        <button
          disabled={loading}
          type='submit'
          className={
            btnBase +
            ' ' +
            (loading ? 'bg-purple-600/80 text-white cursor-wait' : 'bg-gray-800 text-gray-100 hover:bg-gray-700') +
            ' flex items-center justify-center gap-2'
          }
        >
          {loading ? (
            <>
              <Spinner />
              Add
            </>
          ) : (
            'Add'
          )}
        </button>
      </form>
      {error && (
        <p role='alert' className='text-xs text-red-400'>
          {error}
        </p>
      )}
    </div>
  )
}

export default NewSpotForm
