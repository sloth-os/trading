/**
 * Which provider answers. The page names it before anything is sent, so this is the rule of the server
 * (`ProviderService.resolve`); both are tested with `answering.cases.json`.
 */
import type { Provider } from './api'

type Candidate = Pick<Provider, 'id' | 'enabled' | 'is_default' | 'system' | 'demo'>

/** What a conversation or an agent stores: a provider (null: the default one) and one of its models (empty: its default). */
export interface ProviderChoice {
  providerId: number | null
  model: string
}

/**
 * Who answers where no provider is chosen: the user's default, else a shared provider (the administrator's default,
 * else the oldest), else the demo model. An own provider that is not the default answers only where it is chosen.
 */
export function resolveDefaultProvider<Item extends Candidate>(providers: readonly Item[]): Item | null {
  const usable = providers.filter((provider) => provider.enabled)
  const first = (matches: (provider: Item) => boolean) => usable.filter(matches).reduce<Item | null>((oldest, provider) => (oldest === null || provider.id < oldest.id ? provider : oldest), null)
  const shared = (provider: Item) => provider.system && !provider.demo
  return first((provider) => !provider.system && provider.is_default) ?? first((provider) => shared(provider) && provider.is_default) ?? first(shared) ?? first((provider) => provider.demo)
}

export interface Answer<Item> {
  /** Who gets the text; null when nobody would answer. */
  provider: Item | null
  /** The choice does not count: that provider is disabled, or not one the user can use. */
  missed: boolean
  /** The chosen provider, also a disabled one; null when none is chosen or the list does not hold it. */
  chosen: Item | null
}

/** Who answers for a choice. A provider that is disabled or gone counts as not chosen. */
export function answeringProvider<Item extends Candidate>(providers: readonly Item[], { providerId, model }: ProviderChoice): Answer<Item> {
  const chosen = providerId === null ? null : (providers.find((provider) => provider.id === providerId) ?? null)
  if (chosen?.enabled) return { provider: chosen, missed: false, chosen }
  // A model without a provider is what the server keeps of a choice whose provider was deleted.
  return { provider: resolveDefaultProvider(providers), missed: providerId !== null || model !== '', chosen }
}
