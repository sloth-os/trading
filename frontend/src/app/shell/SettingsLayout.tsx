import { Outlet } from 'react-router'

import { EmptyState, PageHeader } from '@/ui'

import type { SettingsSection } from '../feature'
import { SectionNav } from './SectionNav'

/** The settings area: one tab per section registered by the features. */
export function SettingsLayout({ sections }: { sections: readonly SettingsSection[] }) {
  return (
    <div className="flex flex-col gap-4">
      <PageHeader title="Settings" description="Your profile, appearance, security and access for scripts." />
      {sections.length === 0 ? (
        <EmptyState title="No settings available" />
      ) : (
        <>
          <SectionNav titled aria-label="Settings sections" links={sections.map((section) => ({ to: section.path, label: section.label }))} />
          <Outlet />
        </>
      )}
    </div>
  )
}
