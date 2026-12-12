"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { ReactNode, useEffect, useMemo, useState } from "react";
import {
  Activity,
  Blocks,
  ChevronDown,
  ChevronRight,
  FileText,
  Gavel,
  LayoutDashboard,
  LogOut,
  Menu,
  Search,
  ShieldCheck,
  UserRound,
  UserCheck,
  Users,
  X,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";

import { ThemeToggle } from "@/components/common/theme-provider";
import { getMyCollaborations } from "@/services/auth-service";
import { useAuth } from "@/lib/auth-context";
import type { Invitation, User, UserRole } from "@/types/auth";

const roleLabels: Record<UserRole, string> = {
  OWNER: "Will Owner",
  MEMBER: "Member",
  WITNESS: "Witness",
  BENEFICIARY: "Beneficiary",
  LAWYER_VERIFIER: "Legal Verifier",
  ADMINISTRATOR: "Administrator",
};

const collaborationRoleLabels: Record<string, string> = {
  WITNESS: "Witness",
  LAWYER_VERIFIER: "Legal Verifier",
};

type NavigationLink = { label: string; href: string; icon: LucideIcon };
type NavigationGroup = NavigationLink & { children?: NavigationLink[] };

const roleNavigation: Record<UserRole, NavigationGroup[]> = {
  OWNER: [
    { label: "Overview", href: "/dashboard", icon: LayoutDashboard },
    { label: "My Profile", href: "/profile", icon: UserRound },
    { label: "My Wills", href: "/dashboard/wills", icon: FileText, children: [
      { label: "Will Overview", href: "/dashboard/wills", icon: FileText },
      { label: "Beneficiaries", href: "/dashboard/wills#beneficiaries", icon: Users },
    ] },
    { label: "People", href: "/dashboard#people", icon: Users, children: [
      { label: "Lawyers", href: "/dashboard/people/lawyers", icon: Gavel },
      { label: "Witnesses", href: "/dashboard/people/witnesses", icon: UserCheck },
      { label: "Beneficiaries", href: "/dashboard/people/beneficiaries", icon: Users },
    ] },
    { label: "Account Verification", href: "/dashboard#verification", icon: ShieldCheck },
    { label: "Verification Status", href: "/dashboard/verification", icon: Gavel },
    { label: "Recent Activity", href: "/dashboard#activity", icon: Activity },
    { label: "Security", href: "/dashboard#security", icon: ShieldCheck, children: [
      { label: "Account Settings", href: "/profile", icon: UserRound },
      { label: "Change Password", href: "/profile#change-password", icon: ShieldCheck },
    ] },
  ],
  MEMBER: [
    { label: "Overview", href: "/dashboard", icon: LayoutDashboard },
    { label: "My Profile", href: "/profile", icon: UserRound },
    { label: "My Will Information", href: "/dashboard/beneficiary-allocations", icon: FileText },
    { label: "My Will", href: "/dashboard/wills", icon: FileText, children: [
      { label: "Will Overview", href: "/dashboard/wills", icon: FileText },
      { label: "Beneficiaries", href: "/dashboard/wills#beneficiaries", icon: Users },
    ] },
    { label: "Verification Workflow", href: "/dashboard/verification", icon: Gavel },
    { label: "People", href: "/dashboard#role-workspace", icon: Users, children: [
      { label: "My Relationships", href: "/dashboard#role-workspace", icon: Users },
    ] },
    { label: "Recent Activity", href: "/dashboard#activity", icon: Activity },
    { label: "Security", href: "/dashboard#security", icon: ShieldCheck, children: [
      { label: "Account Settings", href: "/profile", icon: UserRound },
      { label: "Change Password", href: "/profile#change-password", icon: ShieldCheck },
    ] },
  ],
  BENEFICIARY: [
    { label: "Overview", href: "/dashboard", icon: LayoutDashboard },
    { label: "My Profile", href: "/profile", icon: UserRound },
    { label: "My Will Information", href: "/dashboard/beneficiary-allocations", icon: FileText },
    { label: "My Relationships", href: "/dashboard#role-workspace", icon: Users },
    { label: "Account Verification", href: "/dashboard#verification", icon: ShieldCheck },
    { label: "Recent Activity", href: "/dashboard#activity", icon: Activity },
    { label: "Security", href: "/dashboard#security", icon: ShieldCheck, children: [
      { label: "Account Settings", href: "/profile", icon: UserRound },
      { label: "Change Password", href: "/profile#change-password", icon: ShieldCheck },
    ] },
  ],
  WITNESS: [
    { label: "Overview", href: "/dashboard", icon: LayoutDashboard },
    { label: "My Profile", href: "/profile", icon: UserRound },
    { label: "Confirmation Requests", href: "/dashboard/witness-confirmations", icon: UserCheck },
    { label: "Attestation Status", href: "/dashboard#role-workspace", icon: UserCheck },
    { label: "Account Verification", href: "/dashboard#verification", icon: ShieldCheck },
    { label: "Recent Activity", href: "/dashboard#activity", icon: Activity },
    { label: "Security", href: "/dashboard#security", icon: ShieldCheck, children: [
      { label: "Account Settings", href: "/profile", icon: UserRound },
      { label: "Change Password", href: "/profile#change-password", icon: ShieldCheck },
    ] },
  ],
  LAWYER_VERIFIER: [
    { label: "Overview", href: "/dashboard", icon: LayoutDashboard },
    { label: "My Profile", href: "/profile", icon: UserRound },
    { label: "Open Review Workspace", href: "/dashboard/assigned-wills", icon: FileText },
    { label: "Verify Will", href: "/dashboard/verification", icon: Gavel },
    { label: "Witness Confirmations", href: "/dashboard/witness-confirmations", icon: UserCheck },
    { label: "Recent Activity", href: "/dashboard#activity", icon: Activity },
    { label: "Security", href: "/dashboard#security", icon: ShieldCheck, children: [
      { label: "Account Settings", href: "/profile", icon: UserRound },
      { label: "Change Password", href: "/profile#change-password", icon: ShieldCheck },
    ] },
  ],
  ADMINISTRATOR: [
    { label: "Overview", href: "/dashboard", icon: LayoutDashboard },
    { label: "All Wills", href: "/dashboard/admin/wills", icon: FileText },
    { label: "Blockchain Records", href: "/dashboard/admin/blockchain", icon: Blocks },
    { label: "My Profile", href: "/profile", icon: UserRound },
    { label: "Recent Activity", href: "/dashboard#activity", icon: Activity },
    { label: "Security", href: "/dashboard#security", icon: ShieldCheck, children: [
      { label: "Account Settings", href: "/profile", icon: UserRound },
      { label: "Change Password", href: "/profile#change-password", icon: ShieldCheck },
    ] },
  ],
};

function avatarUrl(url: string | null | undefined) {
  if (!url) return "";
  if (/^https?:\/\//i.test(url)) return url;
  const apiOrigin = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000/api/v1").replace(/\/api\/v1\/?$/, "");
  return `${apiOrigin}${url}`;
}

export function DashboardShell({ children, profileUser }: { children: ReactNode; profileUser?: User | null }) {
  const router = useRouter();
  const pathname = usePathname();
  const { user: authUser, signOut, busy } = useAuth();
  const user = profileUser ?? authUser;
  const userId = user?.id;
  const [search, setSearch] = useState("");
  const [mobileOpen, setMobileOpen] = useState(false);
  const [profileMenuOpen, setProfileMenuOpen] = useState(false);
  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>({ "My Will": true, People: true, Security: true });
  const [collaborations, setCollaborations] = useState<Invitation[]>([]);
  const [collaborationError, setCollaborationError] = useState("");

  useEffect(() => {
    if (userId == null) return;
    let active = true;
    getMyCollaborations()
      .then(({ data }) => {
        if (active) {
          setCollaborations(data);
          setCollaborationError("");
        }
      })
      .catch((requestError: unknown) => {
        if (active) setCollaborationError(requestError instanceof Error ? requestError.message : "Unable to load will-specific navigation.");
      });
    return () => {
      active = false;
    };
  }, [userId]);

  const links = useMemo(() => {
    if (!user) return roleNavigation.MEMBER;
    const result = [...roleNavigation[user.role]];
    const scopedRoles = new Set(collaborations.map((invitation) => invitation.role));
    if (user.role !== "WITNESS" && scopedRoles.has("WITNESS")) {
      result.push(
        { label: "Witness Confirmations", href: "/dashboard/witness-confirmations", icon: UserCheck },
        { label: "Witness Attestations", href: "/dashboard#role-workspace", icon: UserCheck },
      );
    }
    if (user.role !== "LAWYER_VERIFIER" && scopedRoles.has("LAWYER_VERIFIER")) {
      result.push(
        { label: "Open Review Workspace", href: "/dashboard/assigned-wills", icon: FileText },
        { label: "Verify Will", href: "/dashboard/verification", icon: Gavel },
      );
    }
    return result;
  }, [user, collaborations]);
  const collaborationRoleSummary = [...new Set(collaborations.map((invitation) => invitation.role))]
    .map((role) => collaborationRoleLabels[role] ?? role)
    .join(", ");
  const visibleLinks = useMemo(
    () => links.flatMap((group) => {
      const query = search.trim().toLowerCase();
      if (!query) return [group];
      if (group.label.toLowerCase().includes(query)) return [group];
      const children = group.children?.filter((child) => child.label.toLowerCase().includes(query));
      return children?.length ? [{ ...group, children }] : [];
    }),
    [links, search],
  );
  const name = user ? `${user.first_name} ${user.last_name}`.trim() : "WillChain Member";

  async function handleSignOut() {
    await signOut();
    router.push("/login");
  }

  return (
    <div className="dashboard-shell">
      <aside className={`dashboard-sidebar ${mobileOpen ? "is-open" : ""}`}>
        <Link href="/dashboard" className="dashboard-sidebar-brand" onClick={() => setMobileOpen(false)}>
          <span className="dashboard-logo"><ShieldCheck size={20} /></span>
          <span><strong>WillChain SL</strong><small>Secure wills. Trusted futures.</small></span>
        </Link>
        <nav aria-label="Role-specific navigation" className="dashboard-sidebar-nav">
          {visibleLinks.map(({ label, href, icon: Icon, children }) => {
            const targetPath = href.split("#")[0];
            const childActive = children?.some((child) => {
              const childPath = child.href.split("#")[0];
              return pathname === childPath || (childPath !== "/dashboard" && pathname.startsWith(`${childPath}/`));
            });
            const active = ((pathname === targetPath && (targetPath !== "/dashboard" || href === "/dashboard")) || childActive || (label === "People" && pathname.startsWith("/dashboard/people/")));
            return (
              <div className="dashboard-nav-item" key={label}>
                {children ? (
                  <button type="button" className={`dashboard-nav-link dashboard-nav-group ${active ? "active" : ""}`} aria-expanded={Boolean(expandedGroups[label])} onClick={() => setExpandedGroups((current) => ({ ...current, [label]: !current[label] }))}>
                    <Icon size={17} /><span>{label}</span>{expandedGroups[label] ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                  </button>
                ) : (
                  <Link href={href} aria-current={active ? "page" : undefined} className={`dashboard-nav-link ${active ? "active" : ""}`} onClick={() => setMobileOpen(false)}>
                    <Icon size={17} /> <span>{label}</span>
                  </Link>
                )}
                {children && (expandedGroups[label] || Boolean(search.trim())) && <div className="dashboard-nav-children">{children.map((child) => {
                  const ChildIcon = child.icon;
                  const childPath = child.href.split("#")[0];
                  const childIsActive = pathname === childPath || (childPath !== "/dashboard" && pathname.startsWith(`${childPath}/`));
                  return <Link key={`${label}-${child.label}`} href={child.href} aria-current={childIsActive ? "page" : undefined} className={`dashboard-nav-child ${childIsActive ? "active" : ""}`} onClick={() => setMobileOpen(false)}><ChildIcon size={14} /><span>{child.label}</span></Link>;
                })}</div>}
              </div>
            );
          })}
          {visibleLinks.length === 0 && <p className="dashboard-no-results">No matching navigation.</p>}
          {collaborationError && <p className="dashboard-no-results" role="alert">{collaborationError}</p>}
        </nav>
        <div className="dashboard-sidebar-private"><ShieldCheck size={17} /><span><strong>Protected Workspace</strong><small>Your data is secure and private.</small></span></div>
      </aside>

      {mobileOpen && <button type="button" className="dashboard-sidebar-backdrop" aria-label="Close navigation" onClick={() => setMobileOpen(false)} />}

      <div className="dashboard-main">
        <header className="dashboard-topbar">
          <button type="button" className="dashboard-mobile-menu" aria-label={mobileOpen ? "Close navigation" : "Open navigation"} aria-expanded={mobileOpen} onClick={() => setMobileOpen((open) => !open)}>{mobileOpen ? <X size={19} /> : <Menu size={19} />}</button>
          <label className="dashboard-search"><Search size={16} /><input aria-label="Search navigation" placeholder="Search navigation..." value={search} onChange={(event) => setSearch(event.target.value)} /></label>
          <div className="dashboard-topbar-actions">
            <ThemeToggle />
            <Link href="/dashboard#activity" className="dashboard-notification-button" aria-label="View recent activity"><Activity size={18} /></Link>
            {user && <div className="dashboard-user-menu">
              <button type="button" className="dashboard-user-chip" aria-haspopup="menu" aria-expanded={profileMenuOpen} onClick={() => setProfileMenuOpen((open) => !open)}>
                <span className="dashboard-user-avatar">{avatarUrl(user.avatar) ? <img src={avatarUrl(user.avatar)} alt="" /> : name.slice(0, 1).toUpperCase()}</span>
                <span><strong>{name}</strong><small>{roleLabels[user.role]}{collaborationRoleSummary ? ` · ${collaborationRoleSummary} (will-scoped)` : ""}</small></span>
                <ChevronDown size={14} />
              </button>
              {profileMenuOpen && <div className="dashboard-user-dropdown" role="menu">
                <Link href="/profile" role="menuitem" onClick={() => setProfileMenuOpen(false)}>My Profile</Link>
                <Link href="/dashboard" role="menuitem" onClick={() => setProfileMenuOpen(false)}>Overview</Link>
                <button type="button" role="menuitem" disabled={busy} onClick={handleSignOut}><LogOut size={14} /> Sign out</button>
              </div>}
            </div>}
          </div>
        </header>
        <main className="dashboard-content">{children}</main>
        <footer className="dashboard-footer"><span>WillChain SL</span><span>Protected Workspace</span><span>Secure access by role</span></footer>
      </div>
    </div>
  );
}
