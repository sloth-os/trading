/**
 * Icons as inline SVG components (no icon font, no remote assets). 24×24 grid, 1.75px strokes,
 * `currentColor`. Icons are decorative by default (`aria-hidden`); pass `title` to give one a name.
 */
import type { ReactNode, SVGProps } from 'react'

export interface IconProps extends Omit<SVGProps<SVGSVGElement>, 'children'> {
  /** Pixel size of the square icon. */
  size?: number
  /** Accessible name. Without it the icon is hidden from assistive technology. */
  title?: string
}

export type IconComponent = (props: IconProps) => ReactNode

function createIcon(name: string, content: ReactNode): IconComponent {
  function Icon({ size = 16, title, className, ...rest }: IconProps) {
    return (
      <svg
        xmlns="http://www.w3.org/2000/svg"
        width={size}
        height={size}
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth={1.75}
        strokeLinecap="round"
        strokeLinejoin="round"
        className={className ? `shrink-0 ${className}` : 'shrink-0'}
        role={title ? 'img' : undefined}
        aria-hidden={title ? undefined : true}
        aria-label={title}
        focusable="false"
        {...rest}
      >
        {content}
      </svg>
    )
  }
  Icon.displayName = `${name}Icon`
  return Icon
}

export const SearchIcon = createIcon('Search', <><circle cx="11" cy="11" r="7" /><path d="m20 20-3.9-3.9" /></>)
export const BellIcon = createIcon('Bell', <><path d="M6 9a6 6 0 0 1 12 0c0 6 2.5 7 2.5 7h-17S6 15 6 9Z" /><path d="M10 20a2 2 0 0 0 4 0" /></>)
export const UserIcon = createIcon('User', <><circle cx="12" cy="8" r="4" /><path d="M4 21a8 8 0 0 1 16 0" /></>)
export const UsersIcon = createIcon('Users', <><circle cx="9" cy="8" r="3.5" /><path d="M2.5 20a6.5 6.5 0 0 1 13 0" /><path d="M16 4.6a3.5 3.5 0 0 1 0 6.8" /><path d="M18 14.5a6.5 6.5 0 0 1 3.5 5.5" /></>)
export const ChevronDownIcon = createIcon('ChevronDown', <path d="m6 9 6 6 6-6" />)
export const ChevronUpIcon = createIcon('ChevronUp', <path d="m6 15 6-6 6 6" />)
export const ChevronLeftIcon = createIcon('ChevronLeft', <path d="m15 6-6 6 6 6" />)
export const ChevronRightIcon = createIcon('ChevronRight', <path d="m9 6 6 6-6 6" />)
export const ChevronsUpDownIcon = createIcon('ChevronsUpDown', <><path d="m8 9 4-4 4 4" /><path d="m8 15 4 4 4-4" /></>)
export const CheckIcon = createIcon('Check', <path d="m5 12.5 4.5 4.5L19 7.5" />)
export const CloseIcon = createIcon('Close', <><path d="M6 6l12 12" /><path d="M18 6 6 18" /></>)
export const MenuIcon = createIcon('Menu', <><path d="M4 6h16" /><path d="M4 12h16" /><path d="M4 18h16" /></>)
export const MoreIcon = createIcon('More', <><circle cx="5" cy="12" r="1" /><circle cx="12" cy="12" r="1" /><circle cx="19" cy="12" r="1" /></>)
export const PlusIcon = createIcon('Plus', <><path d="M12 5v14" /><path d="M5 12h14" /></>)
export const MinusIcon = createIcon('Minus', <path d="M5 12h14" />)
export const SunIcon = createIcon('Sun', <><circle cx="12" cy="12" r="4" /><path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" /></>)
export const MoonIcon = createIcon('Moon', <path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a7 7 0 1 0 10.5 10.5Z" />)
export const MonitorIcon = createIcon('Monitor', <><rect x="3" y="4" width="18" height="12" rx="2" /><path d="M8 20h8" /><path d="M12 16v4" /></>)
export const SettingsIcon = createIcon('Settings', <><circle cx="12" cy="12" r="3" /><path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2.1 2.1M16.6 16.6l2.1 2.1M5.3 18.7l2.1-2.1M16.6 7.4l2.1-2.1" /></>)
export const SignOutIcon = createIcon('SignOut', <><path d="M9 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h3" /><path d="M16 8l4 4-4 4" /><path d="M20 12H10" /></>)
export const TrashIcon = createIcon('Trash', <><path d="M4 7h16" /><path d="M9 7V4h6v3" /><path d="M6 7l1 13h10l1-13" /><path d="M10 11v5M14 11v5" /></>)
export const CopyIcon = createIcon('Copy', <><rect x="9" y="9" width="11" height="11" rx="2" /><path d="M5 15V6a2 2 0 0 1 2-2h8" /></>)
export const EditIcon = createIcon('Edit', <><path d="M4 20h4L19 9l-4-4L4 16v4Z" /><path d="m13.5 6.5 4 4" /></>)
export const WarningIcon = createIcon('Warning', <><path d="M12 3 2.5 20h19L12 3Z" /><path d="M12 10v4.5" /><path d="M12 17.25v.25" /></>)
export const ErrorIcon = createIcon('Error', <><circle cx="12" cy="12" r="9" /><path d="M12 7.5v5.5" /><path d="M12 16.25v.25" /></>)
export const InfoIcon = createIcon('Info', <><circle cx="12" cy="12" r="9" /><path d="M12 11v5.5" /><path d="M12 7.5v.25" /></>)
export const SuccessIcon = createIcon('Success', <><circle cx="12" cy="12" r="9" /><path d="m8 12.5 2.8 2.8L16 9.5" /></>)
export const ExternalLinkIcon = createIcon('ExternalLink', <><path d="M14 4h6v6" /><path d="M20 4 11 13" /><path d="M18 14v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4" /></>)
export const EyeIcon = createIcon('Eye', <><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12Z" /><circle cx="12" cy="12" r="3" /></>)
export const EyeOffIcon = createIcon('EyeOff', <><path d="M3 3l18 18" /><path d="M10.6 5.1A9.7 9.7 0 0 1 12 5c6.4 0 10 7 10 7a17 17 0 0 1-3.2 4.1" /><path d="M6.5 6.6C3.6 8.5 2 12 2 12s3.6 7 10 7c1.7 0 3.2-.5 4.5-1.200" /><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2" /></>)
export const ArrowUpIcon = createIcon('ArrowUp', <><path d="M12 19V5" /><path d="m6 11 6-6 6 6" /></>)
export const ArrowDownIcon = createIcon('ArrowDown', <><path d="M12 5v14" /><path d="m6 13 6 6 6-6" /></>)
export const ArrowRightIcon = createIcon('ArrowRight', <><path d="M5 12h14" /><path d="m13 6 6 6-6 6" /></>)
export const RefreshIcon = createIcon('Refresh', <><path d="M20 11a8 8 0 0 0-14.3-4.300L4 8.5" /><path d="M4 4v4.500h4.500" /><path d="M4 13a8 8 0 0 0 14.300 4.300L20 15.500" /><path d="M20 20v-4.500h-4.500" /></>)
export const HomeIcon = createIcon('Home', <><path d="M3.500 11 12 4l8.500 7" /><path d="M5.500 9.500V20h13V9.500" /><path d="M10 20v-5.500h4V20" /></>)
export const ChartIcon = createIcon('Chart', <><path d="M4 4v16h16" /><path d="m7.500 15 3.500-4 3 2.500 4.500-6" /></>)
export const CandlesIcon = createIcon('Candles', <><path d="M7 3v4M7 15v5M17 4v3M17 13v7" /><rect x="5" y="7" width="4" height="8" rx="1" /><rect x="15" y="7" width="4" height="6" rx="1" /></>)
export const TradeIcon = createIcon('Trade', <><path d="M4 8h14" /><path d="m14 4 4 4-4 4" /><path d="M20 16H6" /><path d="m10 12-4 4 4 4" /></>)
export const FlaskIcon = createIcon('Flask', <><path d="M9 3h6" /><path d="M10 3v6.500L4.500 19a1.500 1.500 0 0 0 1.300 2.200h12.400a1.500 1.500 0 0 0 1.300-2.200L14 9.500V3" /><path d="M7.500 15h9" /></>)
export const CodeIcon = createIcon('Code', <><path d="m8 7-5 5 5 5" /><path d="m16 7 5 5-5 5" /><path d="m13.500 4.500-3 15" /></>)
export const HistoryIcon = createIcon('History', <><path d="M3.500 12a8.500 8.500 0 1 0 2.600-6.100L3.500 8.500" /><path d="M3.500 4v4.500H8" /><path d="M12 7.500V12l3 2" /></>)
export const BotIcon = createIcon('Bot', <><rect x="4" y="8" width="16" height="11" rx="2.500" /><path d="M12 8V4.500" /><circle cx="12" cy="3.500" r="1" /><path d="M9 13v1.500M15 13v1.500" /><path d="M2 12.500v3M22 12.500v3" /></>)
export const SparklesIcon = createIcon('Sparkles', <><path d="M10 3.500 11.800 9l5.200 1.800-5.200 1.800L10 18l-1.800-5.400L3 10.800 8.200 9 10 3.500Z" /><path d="M18.500 3v4M16.500 5h4M18.500 16v4M16.500 18h4" /></>)
export const ShieldIcon = createIcon('Shield', <><path d="M12 3 4.500 6v5.500c0 4.500 3 8 7.500 9.500 4.500-1.500 7.500-5 7.500-9.500V6L12 3Z" /><path d="m9 12 2.200 2.200L15 10.500" /></>)
export const KeyIcon = createIcon('Key', <><circle cx="8" cy="15" r="4.500" /><path d="m11.500 11.500 8-8" /><path d="m16 7 3 3M14 9l2 2" /></>)
export const TableIcon = createIcon('Table', <><rect x="3.500" y="4.500" width="17" height="15" rx="2" /><path d="M3.500 9.500h17M3.500 14.500h17M9.500 4.500v15" /></>)
export const CalendarIcon = createIcon('Calendar', <><rect x="3.500" y="5" width="17" height="15.500" rx="2" /><path d="M3.500 10h17M8 3v4M16 3v4" /></>)
export const ClockIcon = createIcon('Clock', <><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3.500 2" /></>)
export const GlobeIcon = createIcon('Globe', <><circle cx="12" cy="12" r="9" /><path d="M3 12h18" /><path d="M12 3c2.800 3 2.800 15 0 18M12 3c-2.800 3-2.800 15 0 18" /></>)
export const WalletIcon = createIcon('Wallet', <><path d="M4 7.500A2.500 2.500 0 0 1 6.500 5H18v3" /><rect x="4" y="8" width="16.500" height="11.500" rx="2" /><path d="M16.500 13.750h.25" /></>)
export const TrophyIcon = createIcon('Trophy', <><path d="M8 4h8v6a4 4 0 0 1-8 0V4Z" /><path d="M8 6H4.500v1A3.500 3.500 0 0 0 8 10.500M16 6h3.500v1a3.500 3.500 0 0 1-3.500 3.500M12 14v4M8.500 20h7" /></>)
export const InboxIcon = createIcon('Inbox', <><path d="M3.500 13 6 5h12l2.500 8v5.500a1 1 0 0 1-1 1h-15a1 1 0 0 1-1-1V13Z" /><path d="M3.500 13H9a3 3 0 0 0 6 0h5.500" /></>)
export const DownloadIcon = createIcon('Download', <><path d="M12 4v11" /><path d="m7 11 5 5 5-5" /><path d="M5 20h14" /></>)
export const PlayIcon = createIcon('Play', <path d="M7 4.500v15l12-7.500-12-7.500Z" />)
export const PauseIcon = createIcon('Pause', <><path d="M8 5v14" /><path d="M16 5v14" /></>)
export const LockIcon = createIcon('Lock', <><rect x="5" y="10.500" width="14" height="10" rx="2" /><path d="M8 10.500V7.500a4 4 0 0 1 8 0v3" /></>)
export const PaletteIcon = createIcon('Palette', <><path d="M12 3a9 9 0 1 0 0 18c1.400 0 2-1 2-2 0-1.500-1-1.800-1-3 0-1 .800-1.800 2-1.800h2A4 4 0 0 0 21 10.500C21 6.500 17 3 12 3Z" /><path d="M7.500 12h.25M9.500 8h.25M14 7h.25" /></>)
export const DeviceIcon = createIcon('Device', <><rect x="3" y="5" width="13" height="10" rx="1.500" /><path d="M2 18.500h12" /><rect x="17" y="9" width="5" height="10.500" rx="1.200" /></>)
export const PanelRightIcon = createIcon('PanelRight', <><rect x="3.500" y="4.500" width="17" height="15" rx="2" /><path d="M14.500 4.500v15" /></>)
export const DotIcon = createIcon('Dot', <circle cx="12" cy="12" r="4" fill="currentColor" stroke="none" />)

/** The product mark: a rising line on a rounded square. */
export function LogoMark({ size = 24, className }: { size?: number; className?: string }) {
  return (
    <svg xmlns="http://www.w3.org/2000/svg" width={size} height={size} viewBox="0 0 32 32" className={className} aria-hidden="true" focusable="false">
      <rect width="32" height="32" rx="7" fill="var(--sq-accent)" />
      <path d="M6 21l6-6 4 4 9-10" fill="none" stroke="var(--sq-accent-fg)" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
      <circle cx="25" cy="9" r="2.4" fill="var(--sq-accent-fg)" />
    </svg>
  )
}
