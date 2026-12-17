import type { MouseEvent, ReactNode } from "react";
import { ShieldCheck } from "lucide-react";
import { ui } from "@/lib/ui-text";

/** With replace, the back button skips the current page. */
export type Navigate = (path: string, replace?: boolean) => void;

export function PageLink({
  to,
  navigate,
  className,
  current,
  children,
}: {
  to: string;
  navigate: Navigate;
  className?: string;
  current?: boolean;
  children: ReactNode;
}) {
  function follow(event: MouseEvent<HTMLAnchorElement>) {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)
      return;
    event.preventDefault();
    navigate(to);
  }
  return (
    <a href={to} className={className} aria-current={current ? "page" : undefined} onClick={follow}>
      {children}
    </a>
  );
}

export function Brand({ navigate }: { navigate: Navigate }) {
  return (
    <PageLink to="/" navigate={navigate} className="brand">
      <ShieldCheck aria-hidden="true" size={24} /> {ui.brand}
    </PageLink>
  );
}
