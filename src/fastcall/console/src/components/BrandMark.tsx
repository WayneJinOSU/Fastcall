export default function BrandMark({ className = '' }: { className?: string }) {
  return <span className={`brand-mark ${className}`.trim()} aria-hidden="true">
    <svg viewBox="0 0 32 32" fill="none">
      <path d="M7 13v6M11.5 9v14M16 5v22M20.5 10v12M25 13v6" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" />
    </svg>
  </span>;
}
