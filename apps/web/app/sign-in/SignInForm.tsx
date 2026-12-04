"use client";

import { useState, type FormEvent } from "react";
import { ChevronDownIcon, CircleAlertIcon, MailCheckIcon } from "lucide-react";

import {
  NEXT_COOKIE_NAME,
  neutralPasswordSignInError,
  resolvePasswordSignInNext,
  validatePasswordCredentials,
  type SignInErrorCode,
} from "@/app/sign-in/auth-redirect";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Separator } from "@/components/ui/separator";
import { createClient } from "@/lib/supabase/browser";

type SignInFormProps = {
  nextPath: string | null;
  initialError: SignInErrorCode | null;
};

type BusyKind = "orcid" | "github" | "google" | "email" | "password" | null;

type ErrorNotice = {
  title: string;
  description: string;
};

const ERROR_COPY: Record<SignInErrorCode, ErrorNotice> = {
  expired: {
    title: "This link has expired",
    description: "Request a new one-time email link below to sign in.",
  },
  orcid_failed: {
    title: "ORCID sign-in failed",
    description: "The ORCID sign-in could not be completed. Try again or use another method.",
  },
  oauth_failed: {
    title: "Sign-in failed",
    description: "The sign-in could not be completed. Try again or use another method.",
  },
};

const EMAIL_SHAPE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

function storeNextCookie(nextPath: string | null): void {
  const secure = window.location.protocol === "https:" ? "; Secure" : "";
  if (nextPath) {
    document.cookie = `${NEXT_COOKIE_NAME}=${encodeURIComponent(nextPath)}; Path=/; Max-Age=600; SameSite=Lax${secure}`;
  } else {
    document.cookie = `${NEXT_COOKIE_NAME}=; Path=/; Max-Age=0; SameSite=Lax${secure}`;
  }
}

export function SignInForm({ nextPath, initialError }: SignInFormProps) {
  const [busy, setBusy] = useState<BusyKind>(null);
  const [email, setEmail] = useState("");
  const [emailProblem, setEmailProblem] = useState<string | null>(null);
  const [emailSentTo, setEmailSentTo] = useState<string | null>(null);
  const [notice, setNotice] = useState<ErrorNotice | null>(
    initialError ? ERROR_COPY[initialError] : null,
  );
  const [passwordEmail, setPasswordEmail] = useState("");
  const [password, setPassword] = useState("");
  const [passwordError, setPasswordError] = useState<string | null>(null);

  function handleOrcid() {
    setBusy("orcid");
    setNotice(null);
    setPasswordError(null);
    storeNextCookie(nextPath);
    const target = nextPath
      ? `/auth/orcid/start?next=${encodeURIComponent(nextPath)}`
      : "/auth/orcid/start";
    window.location.assign(target);
  }

  async function handleOAuth(provider: "github" | "google") {
    setBusy(provider);
    setNotice(null);
    setPasswordError(null);
    storeNextCookie(nextPath);
    try {
      const supabase = createClient();
      const { error } = await supabase.auth.signInWithOAuth({
        provider,
        options: {
          redirectTo: `${window.location.origin}/auth/callback`,
        },
      });
      if (error) {
        setNotice({
          title: "Sign-in failed",
          description: error.message || ERROR_COPY.oauth_failed.description,
        });
        setBusy(null);
      }
    } catch {
      setNotice(ERROR_COPY.oauth_failed);
      setBusy(null);
    }
  }

  async function handleEmailSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = email.trim();
    if (!EMAIL_SHAPE.test(trimmed)) {
      setEmailProblem("Enter a valid email address.");
      return;
    }

    setBusy("email");
    setEmailProblem(null);
    setPasswordError(null);
    setNotice(null);
    setEmailSentTo(null);
    storeNextCookie(nextPath);

    try {
      const supabase = createClient();
      const { error } = await supabase.auth.signInWithOtp({
        email: trimmed,
        options: {
          emailRedirectTo: `${window.location.origin}/auth/confirm`,
        },
      });
      if (error) {
        setNotice({
          title: "Could not send sign-in link",
          description: error.message || "Try again in a moment or use another sign-in method.",
        });
      } else {
        setEmailSentTo(trimmed);
      }
    } catch {
      setNotice({
        title: "Could not send sign-in link",
        description: "Try again in a moment or use another sign-in method.",
      });
    } finally {
      setBusy(null);
    }
  }

  async function handlePasswordSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const validationError = validatePasswordCredentials(passwordEmail, password);
    if (validationError) {
      setPasswordError(validationError);
      return;
    }

    setBusy("password");
    setPasswordError(null);
    setNotice(null);

    try {
      const supabase = createClient();
      const { data, error } = await supabase.auth.signInWithPassword({
        email: passwordEmail.trim(),
        password,
      });
      if (error || !data.session) {
        setPasswordError(neutralPasswordSignInError());
        setBusy(null);
        return;
      }
      storeNextCookie(null);
      window.location.assign(resolvePasswordSignInNext(nextPath));
    } catch {
      setPasswordError(neutralPasswordSignInError());
      setBusy(null);
    }
  }

  return (
    <Card className="mt-6 max-w-[30rem]">
      <CardHeader>
        <CardTitle>Choose a sign-in method</CardTitle>
        <CardDescription>
          ORCID links your researcher record directly; GitHub, Google and email links create a
          standard session.
        </CardDescription>
      </CardHeader>

      <CardContent className="grid gap-5">
        {notice && (
          <Alert variant="destructive">
            <CircleAlertIcon aria-hidden="true" />
            <AlertTitle>{notice.title}</AlertTitle>
            <AlertDescription>{notice.description}</AlertDescription>
          </Alert>
        )}

        <div className="grid gap-2.5">
          <Button
            type="button"
            variant="outline"
            className="w-full"
            disabled={busy !== null}
            onClick={handleOrcid}
          >
            {busy === "orcid" ? "Opening ORCID..." : "Sign in with ORCID"}
          </Button>
          <Button
            type="button"
            variant="outline"
            className="w-full"
            disabled={busy !== null}
            onClick={() => void handleOAuth("github")}
          >
            {busy === "github" ? "Opening GitHub..." : "Sign in with GitHub"}
          </Button>
          <Button
            type="button"
            variant="outline"
            className="w-full"
            disabled={busy !== null}
            onClick={() => void handleOAuth("google")}
          >
            {busy === "google" ? "Opening Google..." : "Sign in with Google"}
          </Button>
        </div>

        <Separator />

        <form noValidate onSubmit={(event) => void handleEmailSubmit(event)} className="grid gap-3">
          <div className="grid gap-1.5">
            <Label htmlFor="sign-in-email">Email address</Label>
            <Input
              id="sign-in-email"
              name="email"
              type="email"
              autoComplete="email"
              placeholder="researcher@example.edu"
              value={email}
              onChange={(event) => {
                setEmail(event.target.value);
                if (emailProblem) setEmailProblem(null);
              }}
              aria-invalid={emailProblem ? true : undefined}
              aria-describedby={emailProblem ? "sign-in-email-problem" : undefined}
              disabled={busy !== null}
            />
            {emailProblem && (
              <p id="sign-in-email-problem" className="flex items-start gap-2 text-sm text-rose">
                <CircleAlertIcon aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
                <span>{emailProblem}</span>
              </p>
            )}
          </div>

          <Button type="submit" className="w-full" disabled={busy !== null}>
            {busy === "email" ? "Sending link..." : "Send one-time email link"}
          </Button>

          {emailSentTo && (
            <Alert role="status">
              <MailCheckIcon aria-hidden="true" />
              <AlertTitle>Check your email</AlertTitle>
              <AlertDescription>
                We sent a one-time sign-in link to {emailSentTo}. Open it to finish signing in.
              </AlertDescription>
            </Alert>
          )}
        </form>

        <details className="group border-t border-rule pt-4">
          <summary className="flex list-none items-center justify-between gap-2 rounded-sm py-1 text-sm font-medium text-ink-soft transition-[color] hover:text-ink [&::-webkit-details-marker]:hidden">
            <span>Sign in with password</span>
            <ChevronDownIcon
              aria-hidden="true"
              className="size-4 shrink-0 transition-transform duration-150 group-open:rotate-180 motion-reduce:transition-none"
            />
          </summary>

          <form
            noValidate
            onSubmit={(event) => void handlePasswordSubmit(event)}
            className="mt-4 grid gap-3"
          >
            {passwordError && (
              <Alert id="sign-in-password-error" variant="destructive">
                <CircleAlertIcon aria-hidden="true" />
                <AlertTitle>Sign-in failed</AlertTitle>
                <AlertDescription>{passwordError}</AlertDescription>
              </Alert>
            )}

            <div className="grid gap-1.5">
              <Label htmlFor="sign-in-password-email">Account email</Label>
              <Input
                id="sign-in-password-email"
                name="email"
                type="email"
                autoComplete="email"
                placeholder="researcher@example.edu"
                value={passwordEmail}
                onChange={(event) => {
                  setPasswordEmail(event.target.value);
                  if (passwordError) setPasswordError(null);
                }}
                aria-invalid={passwordError ? true : undefined}
                aria-describedby={passwordError ? "sign-in-password-error" : undefined}
                disabled={busy !== null}
              />
            </div>

            <div className="grid gap-1.5">
              <Label htmlFor="sign-in-password">Password</Label>
              <Input
                id="sign-in-password"
                name="password"
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(event) => {
                  setPassword(event.target.value);
                  if (passwordError) setPasswordError(null);
                }}
                aria-invalid={passwordError ? true : undefined}
                aria-describedby={passwordError ? "sign-in-password-error" : undefined}
                disabled={busy !== null}
              />
            </div>

            <Button type="submit" variant="outline" className="w-full" disabled={busy !== null}>
              {busy === "password" ? "Signing in..." : "Sign in"}
            </Button>
          </form>
        </details>
      </CardContent>
    </Card>
  );
}
