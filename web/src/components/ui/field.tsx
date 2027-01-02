/** Form pieces every form shares: the input look, a labelled field, an error line. */

import type { ReactNode } from "react";

export const INPUT =
  "min-h-11 rounded-field border-ink-line bg-surface px-3.5 text-[15px] text-ink transition placeholder:text-muted";

/** A label around its input. `aside` (a link beside the label) sits outside the label,
 * so it isn't read as part of the input's name. `hint` is help under the input: give the
 * input `aria-describedby={hint.id}`. */
export function Field({
  label,
  aside,
  hint,
  children,
}: {
  label: string;
  aside?: ReactNode;
  hint?: { id: string; text: string };
  children: ReactNode;
}) {
  return (
    <div className="relative flex flex-col gap-1.5 text-sm font-semibold">
      <label className="flex flex-col gap-1.5">
        {label}
        {children}
      </label>
      {aside && <span className="absolute top-0 right-0 flex h-5 items-center">{aside}</span>}
      {hint && (
        <p id={hint.id} className="text-xs font-normal text-muted">
          {hint.text}
        </p>
      )}
    </div>
  );
}

export function FormError({ message }: { message: string }) {
  if (!message) return null;
  return (
    <p role="alert" className="rounded-xl border-ink-line bg-rose px-3 py-2 text-sm">
      {message}
    </p>
  );
}
