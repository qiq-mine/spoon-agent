import { tokens } from "../theme";

export function Mark({ size = 28 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true">
      <rect width="32" height="32" rx="9" fill={tokens.accent} />
      <path
        fill="#ffffff"
        d="M16.2 6.2c2.9 0 4.9 2 4.9 4.6 0 2.2-1.4 3.8-3.3 4.4l.6 8.6c.1.7-.4 1.3-1.1 1.3h-2.2c-.7 0-1.2-.6-1.1-1.3l.6-8.6c-1.9-.6-3.3-2.2-3.3-4.4 0-2.6 2-4.6 4.9-4.6z"
      />
    </svg>
  );
}
