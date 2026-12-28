import type { ReactNode } from 'react';

export type IconName =
  | 'sparkle'
  | 'plus'
  | 'check'
  | 'flag'
  | 'refresh'
  | 'download'
  | 'history'
  | 'logout'
  | 'attach'
  | 'send'
  | 'close'
  | 'file'
  | 'image'
  | 'alert'
  | 'inbox'
  | 'back'
  | 'chevron'
  | 'edit'
  | 'clock'
  | 'settings'
  | 'note'
  | 'link'
  | 'tag'
  | 'upload'
  | 'shield'
  | 'calendar'
  | 'map'
  | 'search'
  | 'bell'
  | 'trash';

const ICONS: Record<IconName, ReactNode> = {
  sparkle: (
    <>
      <path d="M12 3.2l1.9 4.9 4.9 1.9-4.9 1.9-1.9 4.9-1.9-4.9L5.2 10l4.9-1.9z" />
      <path d="M18.4 15.4l.9 2.3 2.3.9-2.3.9-.9 2.3-.9-2.3-2.3-.9 2.3-.9z" />
    </>
  ),
  plus: <path d="M12 5.5v13M5.5 12h13" />,
  check: <path d="M5 12.5l4.6 4.6L19 7.5" />,
  flag: (
    <>
      <path d="M6 20.5V4" />
      <path d="M6 4.5h11.5l-2 3.6 2 3.6H6" />
    </>
  ),
  refresh: (
    <>
      <path d="M19.6 12a7.6 7.6 0 1 1-2.4-5.5" />
      <path d="M19.6 4.4v4.2h-4.2" />
    </>
  ),
  download: (
    <>
      <path d="M12 4v10" />
      <path d="M7.4 10.4L12 15l4.6-4.6" />
      <path d="M5 19.5h14" />
    </>
  ),
  history: (
    <>
      <path d="M3.5 12a8.5 8.5 0 1 0 2.5-6" />
      <path d="M3.5 4.3v4.4h4.4" />
      <path d="M12 7.8v4.6l3.2 1.9" />
    </>
  ),
  logout: (
    <>
      <path d="M9.5 4.8H6.3A1.3 1.3 0 0 0 5 6.1v11.8A1.3 1.3 0 0 0 6.3 19h3.2" />
      <path d="M14.6 8.4L18.5 12l-3.9 3.6" />
      <path d="M18.5 12H9.6" />
    </>
  ),
  attach: (
    <>
      <path d="M14 3.4H7.1A1.6 1.6 0 0 0 5.5 5v14a1.6 1.6 0 0 0 1.6 1.6h9.8a1.6 1.6 0 0 0 1.6-1.6V7.9z" />
      <path d="M14 3.4v4.5H18.5" />
      <path d="M12 11.4v5.2" />
      <path d="M9.4 14h5.2" />
    </>
  ),
  send: (
    <>
      <path d="M20.4 3.6L3.9 10.2l6.3 2.7 2.7 6.3z" />
      <path d="M20.4 3.6L10.2 12.9" />
    </>
  ),
  close: <path d="M6.5 6.5l11 11M17.5 6.5l-11 11" />,
  file: (
    <>
      <path d="M14 3.4H7.1A1.6 1.6 0 0 0 5.5 5v14a1.6 1.6 0 0 0 1.6 1.6h9.8a1.6 1.6 0 0 0 1.6-1.6V7.9z" />
      <path d="M14 3.4v4.5H18.5" />
    </>
  ),
  image: (
    <>
      <rect x="3.4" y="4.4" width="17.2" height="15.2" rx="2.4" />
      <circle cx="9" cy="9.8" r="1.4" />
      <path d="M4.6 17.4l4.8-4.9 3.4 3.5 2.2-2.2 4.4 4.4" />
    </>
  ),
  alert: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 7.8v5.1" />
      <path d="M12 16.3h.01" />
    </>
  ),
  inbox: (
    <>
      <path d="M3.4 13.2h5l1.2 2.1h4.8l1.2-2.1h5" />
      <path d="M5.2 5.3h13.6L21 13.2v5.5H3v-5.5z" />
    </>
  ),
  back: (
    <>
      <path d="M19.5 12H4.5" />
      <path d="M10.5 5.5L4 12l6.5 6.5" />
    </>
  ),
  chevron: <path d="M9 5.5l6.5 6.5L9 18.5" />,
  edit: (
    <>
      <path d="M4 20h4.2L19 9.2a2.1 2.1 0 0 0-3-3L5.5 17z" />
      <path d="M13.8 6.4l3.8 3.8" />
    </>
  ),
  clock: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 7.5v4.8l3.2 1.9" />
    </>
  ),
  settings: (
    <>
      <circle cx="12" cy="12" r="3" />
      <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z" />
    </>
  ),
  note: (
    <>
      <path d="M14 3.4H7.1A1.6 1.6 0 0 0 5.5 5v14a1.6 1.6 0 0 0 1.6 1.6h9.8a1.6 1.6 0 0 0 1.6-1.6V7.9z" />
      <path d="M14 3.4v4.5H18.5" />
      <path d="M8.8 11.6h6.4M8.8 15.1h6.4" />
    </>
  ),
  link: (
    <>
      <path d="M10.2 13.8a4.2 4.2 0 0 0 5.9 0l2.6-2.6a4.2 4.2 0 0 0-5.9-5.9l-1.3 1.3" />
      <path d="M13.8 10.2a4.2 4.2 0 0 0-5.9 0l-2.6 2.6a4.2 4.2 0 0 0 5.9 5.9l1.3-1.3" />
    </>
  ),
  tag: (
    <>
      <path d="M20.2 13.3l-6.9 6.9a1.7 1.7 0 0 1-2.4 0L3.6 13V3.8h9.2l7.4 7.1a1.7 1.7 0 0 1 0 2.4z" />
      <circle cx="8.2" cy="8.2" r="1.3" />
    </>
  ),
  upload: (
    <>
      <path d="M12 15V5" />
      <path d="M7.4 9.4L12 4.8l4.6 4.6" />
      <path d="M5 19.5h14" />
    </>
  ),
  shield: (
    <>
      <path d="M12 3.2l7.2 2.8v5.4c0 4.4-2.9 7.7-7.2 9.4-4.3-1.7-7.2-5-7.2-9.4V6z" />
      <path d="M8.7 12l2.2 2.2 4.3-4.4" />
    </>
  ),
  calendar: (
    <>
      <rect x="3.5" y="5" width="17" height="15" rx="2.5" />
      <path d="M8 3.3v3.2M16 3.3v3.2M3.5 10h17" />
    </>
  ),
  map: (
    <>
      <path d="M9 4.5L3.5 6.5v13L9 17.5l6 2 5.5-2v-13L15 6.5l-6-2z" />
      <path d="M9 4.5v13M15 6.5v13" />
    </>
  ),
  search: (
    <>
      <circle cx="11" cy="11" r="6.5" />
      <path d="M16 16l4.5 4.5" />
    </>
  ),
  bell: (
    <>
      <path d="M18 16.5H6l1.6-2.2V10a4.9 4.9 0 0 1 9.8 0v4.3z" />
      <path d="M10 19.2a2 2 0 0 0 4 0" />
      <path d="M12 4.5v1.6" />
    </>
  ),
  trash: (
    <>
      <path d="M4.5 7h15" />
      <path d="M9.5 7V4.8h5V7" />
      <path d="M6.5 7l.9 12.2h9.2L17.5 7" />
      <path d="M10 10.7v5.7M14 10.7v5.7" />
    </>
  ),
};

interface IconProps {
  name: IconName;
  size?: number;
  className?: string;
}

export function Icon({ name, size = 16, className }: IconProps) {
  return (
    <svg
      className={className ? `icon ${className}` : 'icon'}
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
