"use client";

import { useParams } from "next/navigation";

import { CollaboratorInvitation } from "@/app/accept-invitation/page";

export default function RoleInvitationPage() {
  const params = useParams<{ role: string; token: string }>();
  const expectedRole = params.role === "lawyer" || params.role === "witness" ? params.role : undefined;

  return <CollaboratorInvitation token={params.token ?? ""} expectedRole={expectedRole} />;
}
