// Sign in, create an account, play as a guest, or use files from a real Wii U.
import { useState, type FormEvent } from "react";
import { useAccount } from "@inkwell/splatoon/react";
import { Button, Dialog, Tabs, TextField } from "./inkwell/react";

type Mode = "signin" | "signup";

export interface AuthDialogProps {
  open: boolean;
  onClose: () => void;
  /** Already playing as a guest: no point offering it again. */
  hideGuest: boolean;
  /** "Have a Wii U?": run by the caller, since the dialog closes first. */
  onImportWiiU: () => void;
}

export function AuthDialog({ open, onClose, hideGuest, onImportWiiU }: AuthDialogProps) {
  return (
    <Dialog open={open} onClose={onClose}>
      <AuthForm onClose={onClose} hideGuest={hideGuest} onImportWiiU={onImportWiiU} />
    </Dialog>
  );
}

function AuthForm({ onClose, hideGuest, onImportWiiU }: Omit<AuthDialogProps, "open">) {
  const { signIn, signUp, playAsGuest } = useAccount();
  const [mode, setMode] = useState<Mode>("signin");
  const [mismatch, setMismatch] = useState(false);
  const signup = mode === "signup";
  const action = signup ? signUp : signIn;
  const error = mismatch ? "Passwords don't match" : (action.error ?? playAsGuest.error)?.message;

  const switchMode = (m: Mode) => {
    setMode(m);
    setMismatch(false);
    signIn.clearError();
    signUp.clearError();
    playAsGuest.clearError();
  };

  const submit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const v = (n: string) => String(f.get(n) ?? "");
    setMismatch(false);
    if (signup && v("password") !== v("confirm")) {
      setMismatch(true);
      return;
    }
    const ok = signup
      ? await signUp.run({
          username: v("username"), email: v("email"), miiName: v("miiName"), password: v("password"),
          inviteCode: v("inviteCode") || null,
        })
      : await signIn.run({ username: v("username"), password: v("password") });
    if (ok) onClose();
  };

  const guest = async () => {
    if (await playAsGuest.run()) onClose();
  };

  return (
    <form onSubmit={submit} className="grid gap-3">
      <Tabs<Mode>
        className="mb-1 flex w-full [&>*]:flex-1"
        label="Account"
        value={mode}
        onChange={switchMode}
        items={[{ value: "signin", label: "Sign in" }, { value: "signup", label: "Create account" }]}
      />
      <TextField label="Username" name="username" autoComplete="username" minLength={6} maxLength={16} required autoFocus />
      {signup ? <TextField label="Email" name="email" type="email" autoComplete="email" required /> : null}
      {signup ? <TextField label="Name shown in game" name="miiName" maxLength={10} required /> : null}
      <TextField
        label="Password" name="password" type="password" minLength={6} maxLength={16} required
        autoComplete={signup ? "new-password" : "current-password"}
      />
      {signup ? <TextField label="Confirm password" name="confirm" type="password" autoComplete="new-password" maxLength={16} required /> : null}
      {signup ? (
        <TextField label="Invite code" hint="(if this server needs one)" name="inviteCode" autoComplete="off" maxLength={32} />
      ) : null}
      {signup ? (
        <p className="text-xs text-ink-muted">
          6–16 characters. Use letters plus numbers or <code className="text-ink">- _ .</code>
        </p>
      ) : null}
      {error ? <p className="selectable text-[13px] text-err">{error}</p> : null}

      {hideGuest ? null : (
        <button
          type="button"
          onClick={guest}
          disabled={playAsGuest.pending}
          className="rounded-md border-2 border-dashed border-line p-2 text-[13px] text-ink-muted hover:border-violet-text hover:text-ink disabled:opacity-60"
        >
          {playAsGuest.pending ? "Setting up…" : "Play as guest instead"}
        </button>
      )}

      <div className="ik-dialog-actions mt-2">
        <Button variant="link" onClick={() => { onClose(); onImportWiiU(); }}>
          Have a Wii U? Use your own account files
        </Button>
        <span className="flex-1" />
        <Button variant="ghost" size="sm" onClick={onClose}>Cancel</Button>
        <Button type="submit" size="sm" disabled={action.pending} className="whitespace-nowrap">
          {action.pending ? (signup ? "Creating…" : "Signing in…") : signup ? "Create account" : "Sign in"}
        </Button>
      </div>
    </form>
  );
}
