#!/usr/bin/env node
// Run a mock model server by hand, for example to try the provider settings in a browser:
//   node e2e/mock-llm/serve.mjs openai 8931
//   node e2e/mock-llm/serve.mjs claude 8932
// The backend must allow the address: SQ_LLM_ALLOWED_PRIVATE_HOSTS=127.0.0.1:8931,127.0.0.1:8932

import { ClaudeMock } from './claude.mjs'
import { OpenAIMock } from './openai.mjs'

const KINDS = { openai: OpenAIMock, claude: ClaudeMock }
const KEY = 'mock-key'

const [kind, port] = process.argv.slice(2)
if (!KINDS[kind] || !/^\d+$/.test(port ?? '')) {
  console.error('usage: node e2e/mock-llm/serve.mjs openai|claude PORT')
  process.exit(2)
}
const mock = await new KINDS[kind]({ keys: [KEY], models: [`mock-${kind}`] }).listen(Number(port))
mock.server.ref()
console.log(`${kind} mock on http://127.0.0.1:${mock.port}/v1 (key ${KEY}, model mock-${kind})`)
