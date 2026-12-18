/** The JSON view of the strategy editor: the spec as text, with the parser's message when it does not parse. */
import { Button, Callout, Card, CopyButton, Textarea } from '@/ui'

import type { ParseFailure } from './spec'

export interface JsonViewProps {
  text: string
  parseError: ParseFailure | null
  onChange: (text: string) => void
  onFormat: () => void
  disabled?: boolean
}

export function JsonView({ text, parseError, onChange, onFormat, disabled }: JsonViewProps) {
  const where = parseError && parseError.line !== null ? ` (line ${parseError.line}, column ${parseError.column})` : ''
  return (
    <Card
      title="Strategy as JSON"
      description="The same document the form edits. Changes here appear in the form as soon as the text parses."
      actions={
        <div className="flex items-center gap-2">
          <CopyButton text={text} size="sm" />
          <Button size="sm" onClick={onFormat} disabled={disabled || parseError !== null}>
            Format
          </Button>
        </div>
      }
    >
      <div className="flex flex-col gap-2">
        {parseError ? (
          <Callout tone="danger" title={`The text is not a valid strategy document${where}`}>
            <span id="spec-json-error">{parseError.message}</span>
          </Callout>
        ) : null}
        <Textarea
          mono
          aria-label="Strategy JSON"
          aria-invalid={parseError ? true : undefined}
          aria-describedby={parseError ? 'spec-json-error' : undefined}
          value={text}
          disabled={disabled}
          spellCheck={false}
          rows={Math.min(40, Math.max(16, text.split('\n').length + 1))}
          className="text-xs leading-5"
          onChange={(event) => onChange(event.target.value)}
        />
      </div>
    </Card>
  )
}
