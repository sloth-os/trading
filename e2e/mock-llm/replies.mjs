// What the scripted model of both mock servers answers: a pure function of the request, so that a journey
// always sees the same conversation.
//
//   a response schema          -> a JSON document that satisfies it
//   JSON mode without a schema -> an object with every property the message calls a "key"
//   tools named in the message -> one call per named tool (several calls travel in one turn)
//   tool results               -> a sentence that names the tools that answered
//   anything else              -> a sentence that repeats the question

/** Every prose answer starts with these words, so that a test can look for (the absence of) model output. */
export const ANSWER = 'Scripted test answer'

const SYMBOL = /(?<![A-Za-z0-9])(?:SYN-[A-Z]{2,6}|[A-Z]{2,5})(?![A-Za-z0-9])/g
/** What the platform puts in front of the user's words; it names tools and symbols the user did not. */
const CONTEXT_BLOCK = /<context>[\s\S]*?<\/context>/g
const SCHEMA_IN_PROMPT = /JSON Schema:\s*(\{[\s\S]*)$/

/** The schema a request carries in its prompt (structured output without a protocol parameter), or null. */
export function schemaInPrompt(system) {
  const match = SCHEMA_IN_PROMPT.exec(system)
  if (!match) return null
  try {
    return JSON.parse(match[1])
  } catch {
    return null
  }
}

function resolveRef(root, node) {
  if (typeof node?.$ref !== 'string') return node
  return node.$ref
    .replace(/^#\//, '')
    .split('/')
    .reduce((at, key) => at?.[key], root)
}

function clampNumber(value, node) {
  let number = value
  if (node.minimum !== undefined) number = Math.max(number, node.minimum)
  if (node.exclusiveMinimum !== undefined && number <= node.exclusiveMinimum) number = node.exclusiveMinimum + 1
  if (node.maximum !== undefined) number = Math.min(number, node.maximum)
  return number
}

/**
 * A value that satisfies `schema`: the first enum member, null where null is allowed, one element per array.
 * `known` maps property names to the values to use instead, wherever such a property occurs.
 */
export function fillSchema(schema, known = {}, root = schema, name = 'value') {
  const node = resolveRef(root, schema)
  if (node.const !== undefined) return node.const
  if (Array.isArray(node.enum)) return node.enum[0]
  const branches = node.anyOf ?? node.oneOf
  if (branches) return branches.some((branch) => branch.type === 'null') ? null : fillSchema(branches[0], known, root, name)
  const types = [node.type].flat()
  if (types.includes('null')) return null
  switch (types[0]) {
    case 'object': {
      const wanted = new Set([...(node.required ?? []), ...Object.keys(node.properties ?? {}).filter((key) => key in known)])
      return Object.fromEntries([...wanted].map((key) => [key, key in known ? known[key] : fillSchema(node.properties?.[key] ?? {}, known, root, key)]))
    }
    case 'array':
      return node.maxItems === 0 ? [] : [fillSchema(node.items ?? { type: 'string' }, known, root, name)]
    case 'integer':
      return Math.round(clampNumber(1, node))
    case 'number':
      return clampNumber(0.5, node)
    case 'boolean':
      return true
    default:
      return `${ANSWER}: ${name.replaceAll('_', ' ')}.`
  }
}

/** The arguments of one call: what the message says about a property, else a value the schema accepts. */
function callArguments(schema, message, spokenText) {
  const symbols = [...new Set(message.match(SYMBOL) ?? [])]
  const args = {}
  for (const [name, raw] of Object.entries(schema.properties ?? {})) {
    const node = resolveRef(schema, raw)
    const options = (node.enum ?? (node.anyOf ?? []).flatMap((branch) => branch.enum ?? [])).filter((option) => typeof option === 'string')
    const spoken = options.find((option) => new RegExp(`\\b${option}\\b`, 'i').test(message))
    const quantity = /(?<![\w.-])(\d+(?:\.\d+)?)(?![\w.])/.exec(message)
    if (name === 'symbols' && symbols.length > 0) args[name] = symbols
    else if (name === 'symbol' && symbols.length > 0) args[name] = symbols[0]
    else if (name === 'text' && spokenText) args[name] = spokenText
    else if (name === 'quantity' && quantity) args[name] = Number(quantity[1])
    else if (spoken !== undefined) args[name] = spoken
    else if ((schema.required ?? []).includes(name)) args[name] = node.default !== undefined ? node.default : fillSchema(node, {}, schema, name)
  }
  return args
}

/**
 * The answer to a request in neutral form.
 * `request`: `{ message, results, tools: [{ name, schema }], schema, json }`, where `message` is the text of
 * the last user turn, `results` the names of the tools whose results end the conversation (null otherwise)
 * and `json` whether any JSON object will do.
 */
export function replyTo(request, known = {}) {
  if (request.schema) return { text: JSON.stringify(fillSchema(request.schema, known)), toolCalls: [] }
  if (request.json) {
    const keys = [...request.message.matchAll(/key "(\w+)"/g)].map((match) => match[1])
    return { text: JSON.stringify(Object.fromEntries(keys.map((key) => [key, ANSWER]))), toolCalls: [] }
  }
  if (request.results) return { text: `${ANSWER}: ${request.results.join(' and ')} returned data, which this sentence sums up.`, toolCalls: [] }
  const message = request.message.replace(CONTEXT_BLOCK, '').trim()
  const toolCalls = request.tools
    .filter((tool) => new RegExp(`\\b${tool.name}\\b`).test(message))
    .flatMap((tool) => {
      const texts = [...message.matchAll(/\bthe text (\w+)/g)].map((match) => match[1])
      return (texts.length > 0 ? texts : [null]).map((text) => ({ name: tool.name, args: callArguments(tool.schema, message, text) }))
    })
  if (toolCalls.length > 0) return { text: `${ANSWER}: looking that up.`, toolCalls }
  return { text: `${ANSWER}: you wrote “${message.replace(/\s+/g, ' ').slice(0, 120)}”.`, toolCalls: [] }
}

export function pieces(text, size) {
  return Array.from({ length: Math.ceil(text.length / size) }, (_, index) => text.slice(index * size, (index + 1) * size))
}

/** A plausible token count: four characters each. */
export function tokens(text) {
  return Math.max(1, Math.ceil(text.length / 4))
}
