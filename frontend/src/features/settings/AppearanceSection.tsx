import { useMemo } from 'react'

import { usePreferences, type ColorConvention, type ThemeChoice } from '@/lib/preferences'
import { Card, Change, Field, RadioGroup, Select, Switch, useToast } from '@/ui'

const BROWSER_ZONE = '__browser__'

function listTimeZones(): string[] {
  try {
    const names = Intl.supportedValuesOf('timeZone')
    return names.includes('UTC') ? names : ['UTC', ...names] // Chromium leaves it out
  } catch {
    return ['UTC', 'America/New_York', 'America/Chicago', 'America/Los_Angeles', 'Europe/London', 'Europe/Berlin', 'Asia/Tokyo', 'Asia/Shanghai', 'Australia/Sydney']
  }
}

function Sample({ label }: { label: string }) {
  return (
    <span className="flex flex-wrap items-center gap-x-3">
      <span>{label}</span>
      <span className="flex items-center gap-2 text-xs">
        <Change value="0.0123" kind="percent" />
        <Change value="-0.0087" kind="percent" />
      </span>
    </span>
  )
}

export function AppearanceSection() {
  const preferences = usePreferences()
  const toast = useToast()
  const onError = (error: unknown) => toast.error('Could not save the preference', error)
  const zones = useMemo(() => {
    const names = listTimeZones()
    const browser = Intl.DateTimeFormat().resolvedOptions().timeZone
    const all = preferences.timeZonePreference && !names.includes(preferences.timeZonePreference) ? [preferences.timeZonePreference, ...names] : names
    return [{ value: BROWSER_ZONE, label: `Match this browser (${browser})` }, ...all.map((zone) => ({ value: zone, label: zone.replaceAll('_', ' ') }))]
  }, [preferences.timeZonePreference])

  return (
    <div className="grid gap-4 page-lg:grid-cols-2">
      <Card title="Theme" description="Both themes are designed for long sessions; charts follow the theme.">
        <RadioGroup<ThemeChoice>
          aria-label="Theme"
          value={preferences.theme}
          onValueChange={(theme) => preferences.setTheme(theme).catch(onError)}
          options={[
            { value: 'system', label: 'Match system', description: 'Follow the light or dark setting of this device.' },
            { value: 'light', label: 'Light' },
            { value: 'dark', label: 'Dark' },
          ]}
        />
      </Card>
      <Card title="Gain and loss colours" description="Gains and losses always carry a sign and an arrow. The colour is a convention you can choose.">
        <RadioGroup<ColorConvention>
          aria-label="Gain and loss colours"
          value={preferences.colorConvention}
          onValueChange={(convention) => preferences.setColorConvention(convention).catch(onError)}
          options={[
            { value: 'green_up', label: 'Green up, red down', description: 'Common in the Americas and Europe.' },
            { value: 'red_up', label: 'Red up, green down', description: 'Common in East Asian markets.' },
          ]}
        />
        <p className="mt-3 border-t border-line pt-3 text-sm text-muted">
          <Sample label="Preview with your current choice:" />
        </p>
      </Card>
      <Card title="Time zone" description="Times are shown in this zone. Exchange time is available when you point at a time.">
        <Field label="Display time zone" className="max-w-sm">
          <Select
            value={preferences.timeZonePreference ?? BROWSER_ZONE}
            onValueChange={(zone) => preferences.setTimeZone(zone === BROWSER_ZONE ? null : zone).catch(onError)}
            options={zones}
          />
        </Field>
      </Card>
      <Card title="Order ticket" description="The preview of an order can state a fact about your account that bears on it, with your own figures. It never holds an order back, and nobody else sees it.">
        <Switch
          checked={preferences.orderRemarks}
          onCheckedChange={(shown) => void preferences.setOrderRemarks(shown).catch(onError)}
          label="Remarks in the order ticket"
          description="For example the share of the account that one symbol would make up. One at a time, and each at most once a day for a symbol."
        />
      </Card>
    </div>
  )
}
