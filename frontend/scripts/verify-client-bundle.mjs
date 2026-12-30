import fs from 'node:fs'
import path from 'node:path'

const chunksDir = path.resolve(process.cwd(), '.next/static/chunks')
const forbiddenPatterns = [
  { label: 'renderToStaticMarkup', pattern: 'renderToStaticMarkup' },
  { label: '@radix-ui/themes', pattern: '@radix-ui/themes' },
  { label: 'radix-themes', pattern: 'radix-themes' },
]

if (!fs.existsSync(chunksDir)) {
  console.error(`Bundle verification failed: ${chunksDir} does not exist. Run "npm run build" first.`)
  process.exit(1)
}

const jsFiles = fs.readdirSync(chunksDir).filter(file => file.endsWith('.js'))
const violations = []

for (const file of jsFiles) {
  const content = fs.readFileSync(path.join(chunksDir, file), 'utf8')
  for (const { label, pattern } of forbiddenPatterns) {
    if (content.includes(pattern)) {
      violations.push({ file, label })
    }
  }
}

if (violations.length > 0) {
  console.error('Bundle verification failed: forbidden server/theme modules detected in client chunks:')
  for (const v of violations) {
    console.error(`  - ${v.file}: matched "${v.label}"`)
  }
  process.exit(1)
}

console.log(`Bundle verification passed: checked ${jsFiles.length} client chunks with 0 forbidden references.`)
