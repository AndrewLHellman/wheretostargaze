export default function Spinner() {
  return (
    <svg className='animate-spin h-4 w-4 text-white' viewBox='0 0 24 24' fill='none' aria-hidden='true'>
      <circle className='opacity-25' cx='12' cy='12' r='10' stroke='currentColor' strokeWidth='3' />
      <path className='opacity-75' d='M4 12a8 8 0 0 1 8-8' stroke='currentColor' strokeWidth='3' strokeLinecap='round' />
    </svg>
  )
}
