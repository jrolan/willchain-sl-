"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { FormEvent, Suspense, useEffect, useState } from "react";
import { Gavel, ShieldCheck, UserCheck } from "lucide-react";

import { AuthShell, Field } from "@/components/auth/auth-shell";
import { useAuth } from "@/lib/auth-context";
import { acceptInvitation, acceptRoleInvitation, ApiRequestError, getInvitationDetail, getRoleInvitationDetail } from "@/services/auth-service";
import type { InvitationDetail } from "@/types/auth";

function InvitationLoading() {
  return (
    <main className="shell">
      <div className="panel text-center">
        <div className="brand">WILLCHAIN SL</div>
        <h2>Verifying invitation...</h2>
        <p className="text-[#809189]">Checking estate invitation credentials...</p>
      </div>
    </main>
  );
}

export default function AcceptInvitationPage() {
  return (
    <Suspense fallback={<InvitationLoading />}>
      <LegacyInvitationContent />
    </Suspense>
  );
}

function LegacyInvitationContent() {
  const searchParams = useSearchParams();
  return <CollaboratorInvitation token={searchParams.get("token") ?? ""} />;
}

export function CollaboratorInvitation({ token, expectedRole }: { token: string; expectedRole?: "lawyer" | "witness" }) {
  const router = useRouter();
  const { user, signIn, signOut, initialLoading, busy: authBusy } = useAuth();

  const [loading, setLoading] = useState(true);
  const [invitation, setInvitation] = useState<InvitationDetail | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [verificationSent, setVerificationSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [resendingVerification, setResendingVerification] = useState(false);
  const [mode, setMode] = useState<"register" | "login">("register");

  const [form, setForm] = useState({
    email: "",
    first_name: "",
    last_name: "",
    phone_number: "",
    password: "",
    password_confirmation: "",
  });

  useEffect(() => {
    if (!token) return;

    (expectedRole ? getRoleInvitationDetail(expectedRole, token) : getInvitationDetail(token))
      .then((res) => {
        setInvitation(res.data);
        setForm((prev) => ({
          ...prev,
          email: res.data.email,
          first_name: res.data.first_name || "",
          last_name: res.data.last_name || "",
        }));
        setMode(res.data.account_exists ? "login" : "register");
      })
      .catch((err) => {
        setError(err instanceof Error ? err.message : "Failed to load invitation.");
      })
      .finally(() => {
        setLoading(false);
      });
  }, [expectedRole, token]);

  async function register(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setNotice("");
    setVerificationSent(false);
    setBusy(true);
    try {
      const payload = {
        email: form.email,
        first_name: form.first_name,
        last_name: form.last_name,
        phone_number: form.phone_number,
        password: form.password,
        password_confirmation: form.password_confirmation,
      };
      const response = expectedRole
        ? await acceptRoleInvitation(expectedRole, token, payload)
        : await acceptInvitation({ token, ...payload });
      setNotice(response.message);
      setVerificationSent(true);
    } catch (submitErr) {
      if (submitErr instanceof ApiRequestError && submitErr.code === "ACCOUNT_EXISTS") {
        setMode("login");
        setError("An account already exists for this invited email. Sign in with that same email to accept the invitation.");
        return;
      }
      setError(submitErr instanceof Error ? submitErr.message : "Failed to complete registration.");
    } finally {
      setBusy(false);
    }
  }

  async function signInToAccept(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setVerificationSent(false);
    setBusy(true);
    try {
      await signIn(form.email, form.password, token);
      setNotice("Signed in. Review and accept the invitation below.");
    } catch (submitErr) {
      setError(submitErr instanceof Error ? submitErr.message : "Could not sign in.");
    } finally {
      setBusy(false);
    }
  }

  async function acceptForSignedInUser() {
    setError("");
    setNotice("");
    setBusy(true);
    try {
      const response = expectedRole
        ? await acceptRoleInvitation(expectedRole, token, {})
        : await acceptInvitation({ token });
      setNotice(response.message);
      router.push("/dashboard");
    } catch (submitErr) {
      setError(submitErr instanceof Error ? submitErr.message : "Could not accept the invitation.");
    } finally {
      setBusy(false);
    }
  }

  async function resendVerification() {
    setError("");
    setNotice("");
    setVerificationSent(false);
    setResendingVerification(true);
    try {
      const response = expectedRole
        ? await acceptRoleInvitation(expectedRole, token, { action: "RESEND_VERIFICATION" })
        : await acceptInvitation({ token, action: "RESEND_VERIFICATION" });
      setNotice(response.message);
      setVerificationSent(response.verification_sent === true);
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "Unable to resend the verification email.");
    } finally {
      setResendingVerification(false);
    }
  }

  function getRoleIcon(role?: string) {
    switch (role) {
      case "LAWYER_VERIFIER":
        return <Gavel size={22} className="text-[#176b5b]" />;
      case "WITNESS":
        return <UserCheck size={22} className="text-[#176b5b]" />;
      default:
        return <ShieldCheck size={22} className="text-[#176b5b]" />;
    }
  }

  const invitationAccountMismatch = Boolean(
    user && invitation && user.email.toLowerCase() !== invitation.email.toLowerCase(),
  );

  if (loading && token) {
    return <InvitationLoading />;
  }

  if ((!token || error) && !invitation) {
    return (
      <main className="shell">
        <div className="panel">
          <div className="brand">WILLCHAIN SL</div>
          <h2>Invitation Notice</h2>
          <div role="alert" className="notice mb-4">
            {error || "Invitation token is missing from the URL."}
          </div>
          <p className="text-sm text-[#809189]">
            This invitation link may have expired or was already accepted. Contact the Will Owner who sent the invite.
          </p>
          <div className="inline mt-6">
            <Link href="/login">Return to Sign In</Link>
          </div>
        </div>
      </main>
    );
  }

  return (
    <AuthShell
      eyebrow="Estate Collaborator Invitation"
      title="Join WillChain SL."
      description={expectedRole === "lawyer"
        ? "You have been invited as a Lawyer to verify a will on WillChain SL. Create an account to accept."
        : expectedRole === "witness"
          ? `You have been invited as a Witness. You will be asked to confirm that ${invitation?.inviter_name || "the will owner"} wrote this will themselves.`
          : `You have been invited by ${invitation?.inviter_name} as an authorized ${invitation?.role_display}${invitation?.will_title ? ` for “${invitation.will_title}”` : ""}. The invitation does not grant access to private will contents.`}
    >
      <div className="mb-6 flex items-center gap-3 rounded-xl border border-[#c7a86b]/40 bg-[#fffaf0] p-4">
        {getRoleIcon(invitation?.role)}
        <div>
          <p className="text-xs font-bold uppercase tracking-wider text-[#8c5e15]">Assigned Role</p>
          <p className="font-semibold text-[#17372f]">{invitation?.role_display}</p>
        </div>
      </div>

      {error && (
        <div role="alert" className="mb-5 rounded-lg border border-[#d9b8a9] bg-[#fff3ed] px-4 py-3 text-sm leading-6 text-[#8c422c]">
          {error}
        </div>
      )}
      {!user && error && /verify your account|verify your email|inactive|not active/i.test(error) && (
        <button type="button" disabled={resendingVerification} onClick={resendVerification} className="mb-5 rounded-lg border border-[#176b5b] px-4 py-2 text-sm font-semibold text-[#176b5b] disabled:opacity-60">
          {resendingVerification ? "Sending verification email..." : "Resend verification email"}
        </button>
      )}
      {notice && <p role="status" className="mb-5 rounded-lg border border-[#b8d9ca] bg-[#effaf4] px-4 py-3 text-sm leading-6 text-[#176b5b]">{notice}</p>}
      {invitation && <p className="mb-5 text-sm text-[#60776e]">Invitation sent to {invitation.email}{invitation.will_title ? ` for ${invitation.will_title}` : ""}. Accepting it adds only this will-scoped collaboration.</p>}
      {invitation && !user && <p className="mb-5 text-xs leading-5 text-[#809189]">This invitation is bound to the email address below and the assigned role. Neither can be changed during acceptance.</p>}

      {user ? (
        <div className="grid gap-4">
          {invitation && invitation.role !== user.role && (
            <p className="rounded-lg border border-[#dce4df] bg-[#f5f7f6] px-4 py-3 text-sm leading-6 text-[#60776e]">
              Your account role is {user.role.replaceAll("_", " ")}. This invitation adds a {invitation.role_display} assignment for this will only; it does not change your account role.
            </p>
          )}
          {invitationAccountMismatch && (
            <div role="alert" className="rounded-lg border border-[#d9b8a9] bg-[#fff3ed] px-4 py-3 text-sm leading-6 text-[#8c422c]">
              This invitation was sent to {invitation?.email}, but you are signed in as {user.email}. Switch accounts, then sign in or create an account using the invited email address.
            </div>
          )}
          <p className="text-sm text-[#60776e]">Signed in as {user.email}. Accepting adds the invited role for this will only; your global account role stays unchanged, and permissions remain limited to that role.</p>
          <div className="flex flex-wrap gap-3">
            <button type="button" disabled={busy || initialLoading || authBusy || invitationAccountMismatch} onClick={acceptForSignedInUser} className="rounded-lg bg-[#176b5b] px-5 py-3 text-sm font-bold text-white disabled:opacity-60">{busy ? "Accepting..." : "Accept invitation"}</button>
            <button type="button" disabled={busy} onClick={() => signOut()} className="rounded-lg border border-[#cbd8d1] px-5 py-3 text-sm font-bold text-[#17372f]">Switch account</button>
          </div>
        </div>
      ) : notice ? (
        <div className="grid gap-3 text-sm text-[#60776e]">
          {verificationSent ? (
            <>
              <p>After verifying your email, sign in with the invited address below to accept this invitation.</p>
              <button type="button" onClick={() => { setNotice(""); setMode("login"); }} className="w-fit rounded-lg bg-[#176b5b] px-4 py-2 font-semibold text-white">
                Sign in after verification
              </button>
              <button type="button" disabled={resendingVerification} onClick={resendVerification} className="w-fit rounded-lg border border-[#176b5b] px-4 py-2 font-semibold text-[#176b5b] disabled:opacity-60">
                {resendingVerification ? "Sending verification email..." : "Resend verification email"}
              </button>
            </>
          ) : (
            <>
              <p>{notice}</p>
              <button type="button" onClick={() => { setNotice(""); setMode("login"); }} className="w-fit rounded-lg bg-[#176b5b] px-4 py-2 font-semibold text-white">
                Sign in with the invited email
              </button>
            </>
          )}
        </div>
      ) : (
        <>
          <div className="mb-6 flex gap-4 border-b border-[#dce4df] pb-3 text-sm">
            <button type="button" onClick={() => { setMode("register"); setError(""); }} className={mode === "register" ? "font-bold text-[#176b5b]" : "text-[#60776e]"}>Create account</button>
            <button type="button" onClick={() => { setMode("login"); setError(""); }} className={mode === "login" ? "font-bold text-[#176b5b]" : "text-[#60776e]"}>I have an account</button>
          </div>
          <form className="register-form" onSubmit={mode === "register" ? register : signInToAccept}>
            <Field label="Email address" required type="email" autoComplete="email" value={form.email} readOnly />
            {mode === "register" && <div className="register-row">
              <Field label="First name" required value={form.first_name} onChange={(event) => setForm({ ...form, first_name: event.target.value })} />
              <Field label="Last name" required value={form.last_name} onChange={(event) => setForm({ ...form, last_name: event.target.value })} />
            </div>}
            {mode === "register" && <Field label="Phone number" type="tel" placeholder="Optional" value={form.phone_number} onChange={(event) => setForm({ ...form, phone_number: event.target.value })} />}
            <Field label="Password" required type="password" autoComplete={mode === "register" ? "new-password" : "current-password"} value={form.password} onChange={(event) => setForm({ ...form, password: event.target.value })} />
            {mode === "register" && <Field label="Confirm password" required type="password" autoComplete="new-password" value={form.password_confirmation} onChange={(event) => setForm({ ...form, password_confirmation: event.target.value })} />}
            {mode === "register" && <p className="m-0 text-xs leading-5 text-[#809189]">Your account remains pending until you verify your email. Registration does not accept this invitation.</p>}
            <button className="inline-flex h-12 w-fit items-center justify-center rounded-lg bg-[#176b5b] px-5 text-sm font-bold text-white disabled:opacity-60" disabled={busy || initialLoading || authBusy} type="submit">{busy || authBusy ? "Please wait..." : mode === "register" ? "Create account and verify email" : "Sign in"}</button>
          </form>
        </>
      )}
    </AuthShell>
  );
}
