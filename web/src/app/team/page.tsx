"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useSession } from "@/components/session";
import { ErrorAlert, RequireAuth, errorMessage } from "@/components/ui";
import { api } from "@/lib/api";
import { relativeTime } from "@/lib/format";
import type { AuditEntry } from "@/lib/types";

interface Member {
  user_id: string;
  email: string;
  role: string;
}

function Team() {
  const { me } = useSession();
  const [members, setMembers] = useState<Member[]>([]);
  const [audit, setAudit] = useState<AuditEntry[]>([]);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("member");
  const [error, setError] = useState<string | null>(null);
  const isAdmin = me?.role === "owner" || me?.role === "admin";

  const load = useCallback(async () => {
    try {
      const [m, a] = await Promise.all([
        api<Member[]>("/api/v1/org/members"),
        isAdmin ? api<AuditEntry[]>("/api/v1/org/audit") : Promise.resolve([]),
      ]);
      setMembers(m);
      setAudit(a);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [isAdmin]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  async function add(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      await api("/api/v1/org/members", { method: "POST", body: JSON.stringify({ email, role }) });
      setEmail("");
      await load();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  const org = me?.orgs.find((o) => o.id === me.active_org_id);
  return (
    <div>
      <h1>Team</h1>
      <p className="muted">
        Workspace <strong>{org?.name}</strong> · your role: {me?.role}
      </p>
      <ErrorAlert error={error} />
      <div className="grid grid-2" style={{ alignItems: "start" }}>
        <section className="card">
          <h2>Members</h2>
          <table>
            <thead>
              <tr>
                <th>Email</th>
                <th>Role</th>
              </tr>
            </thead>
            <tbody>
              {members.map((m) => (
                <tr key={m.user_id}>
                  <td>{m.email}</td>
                  <td>{m.role}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {isAdmin ? (
            <form onSubmit={add} className="stack" style={{ marginTop: 12 }}>
              <div className="field">
                <label htmlFor="memail">Add an existing user by email</label>
                <input id="memail" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
              </div>
              <div className="field">
                <label htmlFor="mrole">Role</label>
                <select id="mrole" value={role} onChange={(e) => setRole(e.target.value)}>
                  <option value="member">member</option>
                  <option value="admin">admin</option>
                </select>
              </div>
              <button className="btn btn-primary btn-sm">Add member</button>
              <div className="hint">Seats are limited by plan (Team plan: 25).</div>
            </form>
          ) : null}
        </section>
        {isAdmin ? (
          <section className="card">
            <h2>Audit log</h2>
            <table>
              <thead>
                <tr>
                  <th>Action</th>
                  <th>Target</th>
                  <th>When</th>
                </tr>
              </thead>
              <tbody>
                {audit.map((a) => (
                  <tr key={a.id}>
                    <td>
                      <code>{a.action}</code>
                    </td>
                    <td className="small muted">{a.target_type ?? ""}</td>
                    <td className="small muted">{relativeTime(a.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        ) : null}
      </div>
    </div>
  );
}

export default function TeamPage() {
  return (
    <RequireAuth>
      <Team />
    </RequireAuth>
  );
}
