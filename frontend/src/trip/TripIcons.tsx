// 行程工作台自有图标（内联 SVG；不依赖 lucide-react / 共享 Icon，避免新增依赖与耦合）。
import type { ReactNode } from 'react';

export type TripIconName =
  | 'map-pin'
  | 'calendar'
  | 'route'
  | 'sparkle'
  | 'bot'
  | 'send'
  | 'plus'
  | 'refresh'
  | 'undo'
  | 'download'
  | 'chevron-down'
  | 'chevron-right'
  | 'close'
  | 'alert'
  | 'lock'
  | 'trash'
  | 'edit'
  | 'check'
  | 'clock'
  | 'walk'
  | 'car'
  | 'bike'
  | 'transit'
  | 'hotel'
  | 'food'
  | 'indoor'
  | 'shopping'
  | 'compass'
  | 'cloud'
  | 'rain'
  | 'sun'
  | 'history'
  | 'archive'
  | 'info'
  | 'external'
  | 'flag'
  | 'file'
  | 'note';

const ICONS: Record<TripIconName, ReactNode> = {
  'map-pin': (
    <>
      <path d="M12 21s7-5.6 7-11a7 7 0 1 0-14 0c0 5.4 7 11 7 11z" />
      <circle cx="12" cy="10" r="2.6" />
    </>
  ),
  calendar: (
    <>
      <rect x="3.5" y="5" width="17" height="15.5" rx="2.6" />
      <path d="M3.5 9.5h17M8 3.3v3.4M16 3.3v3.4" />
    </>
  ),
  route: (
    <>
      <circle cx="6" cy="18" r="2.2" />
      <circle cx="18" cy="6" r="2.2" />
      <path d="M8.2 18H14a3 3 0 0 0 0-6h-4a3 3 0 0 1 0-6h5.8" />
    </>
  ),
  sparkle: (
    <>
      <path d="M12 3.2l1.9 4.9 4.9 1.9-4.9 1.9-1.9 4.9-1.9-4.9L5.2 10l4.9-1.9z" />
      <path d="M18.4 15.4l.9 2.3 2.3.9-2.3.9-.9 2.3-.9-2.3-2.3-.9 2.3-.9z" />
    </>
  ),
  bot: (
    <>
      <rect x="4" y="8" width="16" height="11.5" rx="3.2" />
      <path d="M12 8V4.5" />
      <circle cx="12" cy="3.6" r="1" />
      <path d="M8.6 12.6h.01M15.4 12.6h.01M9.6 16h4.8" />
    </>
  ),
  send: (
    <>
      <path d="M20.4 3.6L3.9 10.2l6.3 2.7 2.7 6.3z" />
      <path d="M20.4 3.6L10.2 12.9" />
    </>
  ),
  plus: <path d="M12 5.5v13M5.5 12h13" />,
  refresh: (
    <>
      <path d="M19.6 12a7.6 7.6 0 1 1-2.4-5.5" />
      <path d="M19.6 4.4v4.2h-4.2" />
    </>
  ),
  undo: (
    <>
      <path d="M9 14L4 9l5-5" />
      <path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11" />
    </>
  ),
  download: (
    <>
      <path d="M12 4v10" />
      <path d="M7.4 10.4L12 15l4.6-4.6" />
      <path d="M5 19.5h14" />
    </>
  ),
  'chevron-down': <path d="M6 9.2l6 6 6-6" />,
  'chevron-right': <path d="M9 5.8l6.2 6.2L9 18.2" />,
  close: <path d="M6.5 6.5l11 11M17.5 6.5l-11 11" />,
  alert: (
    <>
      <path d="M12 3.8L2.7 19.6h18.6z" />
      <path d="M12 9.6v4.8M12 17.2h.01" />
    </>
  ),
  lock: (
    <>
      <rect x="5" y="10.4" width="14" height="9.6" rx="2.2" />
      <path d="M8.2 10.4V8a3.8 3.8 0 0 1 7.6 0v2.4" />
    </>
  ),
  trash: (
    <>
      <path d="M4.5 7h15M9.5 7V4.5h5V7M6.5 7l.8 12.5h9.4L17.5 7" />
      <path d="M10 11v5M14 11v5" />
    </>
  ),
  edit: (
    <>
      <path d="M4 20h4.2L19 9.2a2.1 2.1 0 0 0-3-3L5.5 17z" />
      <path d="M13.8 6.4l3.8 3.8" />
    </>
  ),
  check: <path d="M5 12.5l4.6 4.6L19 7.5" />,
  clock: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 7.5v4.8l3.2 1.9" />
    </>
  ),
  walk: (
    <>
      <circle cx="13.2" cy="4.4" r="1.7" />
      <path d="M11.3 21l1.5-6.2-2.9-3.2 1.1-4.2 3.5 1.7 1.9 2.8 2.3.8" />
      <path d="M14.3 14.8l3.2 6.2" />
    </>
  ),
  car: (
    <>
      <path d="M4 15.5l1.7-5.2A2.2 2.2 0 0 1 7.8 9h8.4a2.2 2.2 0 0 1 2.1 1.3L20 15.5V19h-2.1M4 19v-3.5" />
      <path d="M4 15.5h16" />
      <circle cx="7.8" cy="17.7" r="1.5" />
      <circle cx="16.2" cy="17.7" r="1.5" />
    </>
  ),
  bike: (
    <>
      <circle cx="6" cy="16.5" r="3.2" />
      <circle cx="18" cy="16.5" r="3.2" />
      <path d="M6 16.5l4-8h5l3 8M10 8.5h4M12 16.5l2-8" />
    </>
  ),
  transit: (
    <>
      <rect x="5" y="3.5" width="14" height="15" rx="3" />
      <path d="M5 11h14M8.5 21l1.4-2.5M15.5 21l-1.4-2.5" />
      <path d="M8.5 14.5h.01M15.5 14.5h.01" />
    </>
  ),
  hotel: (
    <>
      <path d="M3 19.5v-8M3 16h18v3.5M21 16v-2.5a2 2 0 0 0-2-2h-7.5V16" />
      <circle cx="7.2" cy="10.2" r="1.6" />
    </>
  ),
  food: (
    <>
      <path d="M7 3.5v7M4.5 3.5v4.2a2.5 2.5 0 0 0 5 0V3.5M7 10.5V20.5" />
      <path d="M17 20.5V3.5c2 1.4 3 3.6 3 6.2 0 1.8-1 3.1-3 3.6" />
    </>
  ),
  indoor: (
    <>
      <rect x="5" y="4" width="14" height="16.2" rx="1.8" />
      <path d="M9 8h1.5M13.5 8H15M9 12h1.5M13.5 12H15M10 20.2v-4h4v4" />
    </>
  ),
  shopping: (
    <>
      <path d="M5.2 8h13.6l1 12.2H4.2z" />
      <path d="M8.5 8V6.6a3.5 3.5 0 0 1 7 0V8" />
    </>
  ),
  compass: (
    <>
      <circle cx="12" cy="12" r="8.6" />
      <path d="M15.6 8.4l-2.1 5.1-5.1 2.1 2.1-5.1z" />
    </>
  ),
  cloud: <path d="M7.4 18.6h9.9a3.8 3.8 0 0 0 .4-7.5 6.1 6.1 0 0 0-11.8 1.7 3 3 0 0 0 1.5 5.8z" />,
  rain: (
    <>
      <path d="M7.4 15.4h9.6a3.4 3.4 0 0 0 .3-6.8 5.4 5.4 0 0 0-10.4 1.5 2.7 2.7 0 0 0 .5 5.3z" />
      <path d="M8.5 18.2l-1 2.2M12.5 18.2l-1 2.2M16.5 18.2l-1 2.2" />
    </>
  ),
  sun: (
    <>
      <circle cx="12" cy="12" r="4.2" />
      <path d="M12 2.6v2.2M12 19.2v2.2M2.6 12h2.2M19.2 12h2.2M5.4 5.4l1.6 1.6M17 17l1.6 1.6M18.6 5.4L17 7M7 17l-1.6 1.6" />
    </>
  ),
  history: (
    <>
      <path d="M3.5 12a8.5 8.5 0 1 0 2.5-6" />
      <path d="M3.5 4.3v4.4h4.4" />
      <path d="M12 7.8v4.6l3.2 1.9" />
    </>
  ),
  archive: (
    <>
      <rect x="3.5" y="4.5" width="17" height="4" rx="1.2" />
      <path d="M5 8.5V20h14V8.5M10 12.8h4" />
    </>
  ),
  info: (
    <>
      <circle cx="12" cy="12" r="8.6" />
      <path d="M12 11v5M12 7.8h.01" />
    </>
  ),
  external: (
    <>
      <path d="M14 4.5h5.5V10" />
      <path d="M19.5 4.5L11 13" />
      <path d="M18 14v5.5H4.5V6H10" />
    </>
  ),
  flag: (
    <>
      <path d="M6 20.5V4" />
      <path d="M6 4.5h11.5l-2 3.6 2 3.6H6" />
    </>
  ),
  file: (
    <>
      <path d="M14 3.4H7.1A1.6 1.6 0 0 0 5.5 5v14a1.6 1.6 0 0 0 1.6 1.6h9.8a1.6 1.6 0 0 0 1.6-1.6V7.9z" />
      <path d="M14 3.4v4.5H18.5" />
    </>
  ),
  note: (
    <>
      <path d="M14 3.4H7.1A1.6 1.6 0 0 0 5.5 5v14a1.6 1.6 0 0 0 1.6 1.6h9.8a1.6 1.6 0 0 0 1.6-1.6V7.9z" />
      <path d="M14 3.4v4.5H18.5" />
      <path d="M8.8 11.6h6.4M8.8 15.1h6.4" />
    </>
  ),
};

interface TripIconProps {
  name: TripIconName;
  size?: number;
  className?: string;
}

export function TripIcon({ name, size = 16, className }: TripIconProps) {
  return (
    <svg
      className={className ? 'trip-icon ' + className : 'trip-icon'}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {ICONS[name]}
    </svg>
  );
}

export function placeTypeIcon(type?: string | null): TripIconName {
  switch (type) {
    case 'hotel':
      return 'hotel';
    case 'restaurant':
      return 'food';
    case 'indoor':
      return 'indoor';
    case 'shopping':
      return 'shopping';
    case 'attraction':
      return 'map-pin';
    default:
      return 'compass';
  }
}

export function travelModeIcon(mode?: string | null): TripIconName {
  switch (mode) {
    case 'walking':
      return 'walk';
    case 'driving':
      return 'car';
    case 'bicycling':
      return 'bike';
    case 'transit':
      return 'transit';
    default:
      return 'route';
  }
}

export function weatherIcon(fit?: string | null): TripIconName {
  switch (fit) {
    case 'good':
      return 'sun';
    case 'poor':
      return 'rain';
    case 'caution':
      return 'cloud';
    default:
      return 'cloud';
  }
}
