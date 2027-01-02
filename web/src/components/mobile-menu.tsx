"use client";

import { useId, useState, type KeyboardEvent } from "react";

import { NavPill, pillClass } from "@/components/ui/nav-pill";

/** The public links on small screens, where the top bar has no room for them: a Menu
 * button that opens them below. Closes on a pick or Escape. */
export function MobileMenu({ links }: { links: { href: string; label: string }[] }) {
  const [open, setOpen] = useState(false);
  const id = useId();

  function onKeyDown(event: KeyboardEvent) {
    if (event.key === "Escape") setOpen(false);
  }

  return (
    <div className="relative md:hidden" onKeyDown={onKeyDown}>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((value) => !value)}
        className={pillClass(open)}
      >
        Menu
      </button>
      <ul
        id={id}
        hidden={!open}
        className="absolute top-full right-0 z-10 mt-2 w-max space-y-2 rounded-2xl border-ink-line bg-canvas p-2 shadow-hard-sm"
      >
        {links.map((link) => (
          <li key={link.href}>
            <NavPill href={link.href} onClick={() => setOpen(false)} className="w-full">
              {link.label}
            </NavPill>
          </li>
        ))}
      </ul>
    </div>
  );
}
