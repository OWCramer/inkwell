// Inkwell components for React. Same names and props as the design system's bundle
// (namespace Inkwell); styled by the ik-* classes in ../components.css.
import {
  useEffect, useId, useMemo, useRef, useState,
  type ButtonHTMLAttributes, type HTMLAttributes, type InputHTMLAttributes, type KeyboardEvent, type ReactNode,
  type SelectHTMLAttributes,
} from "react";

export const cx = (...parts: (string | false | null | undefined)[]) => parts.filter(Boolean).join(" ");

/** Small deterministic random, so a Splat with the same seed always has the same shape. */
function rng(seed: number) {
  let s = seed >>> 0 || 1;
  return () => {
    s ^= s << 13; s ^= s >>> 17; s ^= s << 5;
    return ((s >>> 0) % 10000) / 10000;
  };
}

// ---------- Button ----------

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: "lime" | "violet" | "ghost" | "link";
  size?: "sm" | "md" | "big";
  /** A drop of ink on the corner, for the one button that matters most. */
  drip?: boolean;
}

export function Button({ variant = "lime", size = "md", drip, className, children, type = "button", ...rest }: ButtonProps) {
  if (variant === "link") {
    return <button type={type} {...rest} className={cx("ik-link", className)}>{children}</button>;
  }
  return (
    <button type={type} {...rest} className={cx("ik-btn", `ik-btn-${variant}`, size !== "md" && `ik-btn-${size}`, className)}>
      {children}
      {drip && variant !== "ghost" ? <span className="ik-btn-drip ik-blob" aria-hidden="true" /> : null}
    </button>
  );
}

// ---------- Badge ----------

export type Tone = "neutral" | "ok" | "warn" | "err" | "lime" | "violet";

export function Badge({ tone = "neutral", dot = true, className, children, ...rest }: HTMLAttributes<HTMLSpanElement> & { tone?: Tone; dot?: boolean }) {
  return <span {...rest} className={cx("ik-badge", `ik-badge-${tone}`, !dot && "ik-badge-plain", className)}>{children}</span>;
}

// ---------- Panel ----------

export function Panel({ label, className, children, ...rest }: HTMLAttributes<HTMLElement> & { label?: ReactNode }) {
  return (
    <section {...rest} className={cx("ik-panel", className)}>
      {label ? <h2 className="ik-panel-label">{label}</h2> : null}
      <div className="ik-panel-body">{children}</div>
    </section>
  );
}

// ---------- InkMeter ----------

export interface InkMeterProps {
  /** Null or undefined: busy, with no known size (an animated slosh). */
  value?: number | null;
  max?: number;
  label?: ReactNode;
  /** Right-hand text; defaults to the percentage. */
  detail?: ReactNode;
  tone?: "lime" | "violet";
  /** Fraction at or below which the meter turns amber. */
  lowAt?: number;
  className?: string;
}

export function InkMeter({ value, max = 1, label, detail, tone = "lime", lowAt, className }: InkMeterProps) {
  const busy = value == null;
  const pct = busy ? 0 : Math.max(0, Math.min(100, (value / max) * 100));
  const low = !busy && lowAt != null && value / max <= lowAt;
  return (
    <div className={cx("ik-meter", busy && "ik-meter-busy", tone === "violet" && "ik-meter-violet", low && "ik-meter-low", className)}>
      {label || detail ? (
        <div className="ik-meter-head">
          <span>{label}</span>
          <span>{busy ? detail ?? "" : detail ?? `${Math.round(pct)}%`}</span>
        </div>
      ) : null}
      <div
        className="ik-meter-track"
        role="progressbar"
        aria-label={typeof label === "string" ? label : "Progress"}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={busy ? undefined : Math.round(pct)}
      >
        <div className="ik-meter-fill" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

// ---------- Splat ----------

export function Splat({ size = 64, seed = 7, tone = "lime", title, className }: { size?: number; seed?: number; tone?: "lime" | "violet" | "ink"; title?: string; className?: string }) {
  const { d, drops } = useMemo(() => {
    const r = rng(seed);
    const n = 14;
    const pts: [number, number][] = [];
    for (let i = 0; i < n; i++) {
      const a = (i / n) * Math.PI * 2;
      const rad = 30 + r() * 12 * (i % 2 ? 1 : 0.5);
      pts.push([50 + Math.cos(a) * rad, 50 + Math.sin(a) * rad]);
    }
    const f = (v: number) => v.toFixed(1);
    let d = `M${f((pts[0][0] + pts[n - 1][0]) / 2)} ${f((pts[0][1] + pts[n - 1][1]) / 2)}`;
    for (let i = 0; i < n; i++) {
      const c = pts[i], nx = pts[(i + 1) % n];
      d += ` Q${f(c[0])} ${f(c[1])} ${f((c[0] + nx[0]) / 2)} ${f((c[1] + nx[1]) / 2)}`;
    }
    const drops = Array.from({ length: 4 }, () => {
      const da = r() * Math.PI * 2, dd = 42 + r() * 6, dr = 2.5 + r() * 3.5;
      return { cx: f(50 + Math.cos(da) * dd), cy: f(50 + Math.sin(da) * dd), r: f(dr) };
    });
    return { d: d + "Z", drops };
  }, [seed]);
  return (
    <svg
      className={cx("ik-splat", `ik-splat-${tone}`, className)}
      width={size}
      height={size}
      viewBox="0 0 100 100"
      aria-hidden={title ? undefined : true}
      role={title ? "img" : undefined}
    >
      {title ? <title>{title}</title> : null}
      <path d={d} />
      {drops.map((c, i) => <circle key={i} {...c} />)}
    </svg>
  );
}

// ---------- TurfBar ----------

export function TurfBar({ a = 0, b = 0, total, aName = "Your team", bName = "Other team", format = (v: number) => `${v.toFixed(1)}%`, className }: {
  a?: number; b?: number; total?: number; aName?: string; bName?: string; format?: (v: number) => string; className?: string;
}) {
  a = Math.max(0, a);
  b = Math.max(0, b);
  const t = total || Math.max(100, a + b);
  return (
    <div className={cx("ik-turf", className)}>
      <div className="ik-turf-scores">
        <div className="ik-turf-team ik-turf-a"><span className="ik-turf-score">{format(a)}</span><span className="ik-turf-name">{aName}</span></div>
        <div className="ik-turf-team ik-turf-b"><span className="ik-turf-score">{format(b)}</span><span className="ik-turf-name">{bName}</span></div>
      </div>
      <div className="ik-turf-bar" role="img" aria-label={`${aName} ${format(a)}, ${bName} ${format(b)}`}>
        <span className="a" style={{ width: `${(a / t) * 100}%` }} />
        <span className="b" style={{ width: `${(b / t) * 100}%` }} />
      </div>
    </div>
  );
}

// ---------- PlayerSlot ----------

export function PlayerSlot({ name, level = 1, team = "lime", tag, emptyText = "Searching", className }: {
  name?: string | null; level?: number; team?: "lime" | "violet"; tag?: ReactNode; emptyText?: string; className?: string;
}) {
  if (!name) {
    return <div className={cx("ik-slot ik-slot-empty", className)}><span className="ik-slot-name ik-dots">{emptyText}</span></div>;
  }
  return (
    <div className={cx("ik-slot", team === "violet" && "ik-slot-violet", className)}>
      <span className="ik-slot-level" aria-label={`Level ${level}`}>{level}</span>
      <span className="ik-slot-name">{name}</span>
      {tag ? <span className="ik-slot-tag">{tag}</span> : null}
    </div>
  );
}

// ---------- Toggle ----------

export function Toggle({ label, className, ...rest }: Omit<InputHTMLAttributes<HTMLInputElement>, "type"> & { label?: ReactNode }) {
  return (
    <label className={cx("ik-toggle", className)}>
      <input type="checkbox" role="switch" {...rest} />
      <span className="ik-toggle-track" aria-hidden="true"><span className="ik-toggle-knob" /></span>
      {label}
    </label>
  );
}

// ---------- TextField ----------

export interface TextFieldProps extends InputHTMLAttributes<HTMLInputElement> {
  label?: ReactNode;
  /** Muted text after the label, e.g. "(optional)". */
  hint?: ReactNode;
  error?: ReactNode;
}

export function TextField({ label, hint, error, className, id, ...rest }: TextFieldProps) {
  const auto = useId();
  const fid = id ?? auto;
  return (
    <div className={cx("ik-field", !!error && "ik-field-error", className)}>
      {label ? (
        <label className="ik-field-label" htmlFor={fid}>
          {label}
          {hint ? <span className="ik-field-hint"> {hint}</span> : null}
        </label>
      ) : null}
      <input id={fid} aria-invalid={error ? true : undefined} aria-describedby={error ? `${fid}-msg` : undefined} {...rest} />
      {error ? <div className="ik-field-msg" id={`${fid}-msg`}>{error}</div> : null}
    </div>
  );
}

// ---------- Select ----------

export interface SelectProps extends SelectHTMLAttributes<HTMLSelectElement> {
  label?: ReactNode;
  hint?: ReactNode;
}

/** A native select, styled like a TextField. Pass <option>s as children. */
export function Select({ label, hint, className, id, children, ...rest }: SelectProps) {
  const auto = useId();
  const fid = id ?? auto;
  return (
    <div className={cx("ik-field", className)}>
      {label ? (
        <label className="ik-field-label" htmlFor={fid}>
          {label}
          {hint ? <span className="ik-field-hint"> {hint}</span> : null}
        </label>
      ) : null}
      <div className="ik-select">
        <select id={fid} {...rest}>{children}</select>
      </div>
    </div>
  );
}

// ---------- Slider ----------

export function Slider({ label, valueText, className, id, ...rest }: Omit<InputHTMLAttributes<HTMLInputElement>, "type"> & { label?: ReactNode; valueText?: ReactNode }) {
  const auto = useId();
  const fid = id ?? auto;
  return (
    <div className={cx("ik-field", className)}>
      {label ? (
        <label className="ik-field-label ik-slider-head" htmlFor={fid}>
          <span>{label}</span>
          {valueText != null ? <output htmlFor={fid}>{valueText}</output> : null}
        </label>
      ) : null}
      <input type="range" id={fid} className="ik-slider" {...rest} />
    </div>
  );
}

// ---------- Tabs ----------

export interface TabItem<V extends string> { value: V; label: ReactNode }

export function Tabs<V extends string>({ items, value, defaultValue, onChange, label, className }: {
  items: TabItem<V>[]; value?: V; defaultValue?: V; onChange?: (v: V) => void; label?: string; className?: string;
}) {
  const [own, setOwn] = useState<V | undefined>(value ?? defaultValue ?? items[0]?.value);
  const current = value ?? own;
  const pick = (v: V) => {
    if (value == null) setOwn(v);
    onChange?.(v);
  };
  const onKey = (e: KeyboardEvent<HTMLButtonElement>, i: number) => {
    const d = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
    if (!d) return;
    e.preventDefault();
    const j = (i + d + items.length) % items.length;
    pick(items[j].value);
    (e.currentTarget.parentElement?.children[j] as HTMLElement | undefined)?.focus();
  };
  return (
    <div className={cx("ik-tabs", className)} role="tablist" aria-label={label}>
      {items.map((it, i) => {
        const on = it.value === current;
        return (
          <button
            key={it.value}
            type="button"
            role="tab"
            className="ik-tab"
            aria-selected={on}
            tabIndex={on ? 0 : -1}
            onClick={() => pick(it.value)}
            onKeyDown={(e) => onKey(e, i)}
          >
            {it.label}
          </button>
        );
      })}
    </div>
  );
}

// ---------- SetupStep ----------

export function SetupStep({ title, detail, done, action, className }: {
  title: ReactNode; detail?: ReactNode; done?: boolean; action?: ReactNode; className?: string;
}) {
  return (
    <div className={cx("ik-step", done && "ik-step-done", className)}>
      <div className="ik-step-main">
        <span className="ik-step-mark" role="img" aria-label={done ? "Done" : "To do"}>
          {done ? (
            <svg width="12" height="12" viewBox="0 0 12 12" fill="none" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M2.5 6.2 5 8.5 9.5 3.5" />
            </svg>
          ) : null}
        </span>
        <div className="min-w-0">
          <div className="ik-step-title">{title}</div>
          {detail ? <div className="ik-step-sub">{detail}</div> : null}
        </div>
      </div>
      {action ?? null}
    </div>
  );
}

// ---------- Dialog ----------

export interface DialogProps {
  open: boolean;
  /** Called when the player presses Escape or clicks outside. */
  onClose: () => void;
  title?: ReactNode;
  children: ReactNode;
  /** Buttons along the bottom. */
  actions?: ReactNode;
  className?: string;
}

/** A modal on the native <dialog>, so focus, Escape and the backdrop work as the platform does. */
export function Dialog({ open, onClose, title, children, actions, className }: DialogProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) d.showModal();
    if (!open && d.open) d.close();
  }, [open]);
  return (
    <dialog
      ref={ref}
      className={cx("ik-dialog", className)}
      onCancel={(e) => {
        e.preventDefault();
        onCloseRef.current();
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onCloseRef.current();
      }}
    >
      {open ? (
        <div className="ik-dialog-body">
          {title ? <h2 className="ik-dialog-title">{title}</h2> : null}
          {children}
          {actions ? <div className="ik-dialog-actions">{actions}</div> : null}
        </div>
      ) : null}
    </dialog>
  );
}
