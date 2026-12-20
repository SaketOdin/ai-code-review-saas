"use client";

import { useEffect, useState, type FormEvent } from "react";
import { ErrorAlert, RequireAuth, errorMessage } from "@/components/ui";
import { api } from "@/lib/api";
import type { Project } from "@/lib/types";

function rulesFromText(text: string): string[] {
  return text
    .split("\n")
    .map((r) => r.trim())
    .filter(Boolean);
}

function ProjectEditor({ project, onSaved }: { project: Project; onSaved: (p: Project) => void }) {
  const [text, setText] = useState(project.rules.join("\n"));
  const [msg, setMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  async function save() {
    setError(null);
    setMsg(null);
    try {
      const p = await api<Project>(`/api/v1/projects/${project.id}/rules`, {
        method: "PUT",
        body: JSON.stringify({ rules: rulesFromText(text) }),
      });
      onSaved(p);
      setMsg("Saved");
    } catch (e) {
      setError(errorMessage(e));
    }
  }
  return (
    <div className="card stack">
      <h3>{project.name}</h3>
      <label htmlFor={`rules-${project.id}`}>Review rules (one per line)</label>
      <textarea id={`rules-${project.id}`} className="mono" style={{ minHeight: 120 }} value={text}
        onChange={(e) => setText(e.target.value)} />
      <div className="hint">
        The agent reads these with its get_project_rules tool. Wrap a token in backticks (e.g. never call
        `print(`) and the offline reviewer will flag it literally.
      </div>
      <div className="row">
        <button className="btn btn-primary btn-sm" onClick={save}>
          Save rules
        </button>
        {msg ? <span className="small status-completed">{msg}</span> : null}
      </div>
      <ErrorAlert error={error} />
    </div>
  );
}

function Projects() {
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api<Project[]>("/api/v1/projects").then(setProjects).catch((e) => setError(errorMessage(e)));
  }, []);

  async function create(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const p = await api<Project>("/api/v1/projects", { method: "POST", body: JSON.stringify({ name, rules: [] }) });
      setProjects((ps) => [p, ...(ps ?? [])]);
      setName("");
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  return (
    <div style={{ maxWidth: 860 }}>
      <h1>Projects</h1>
      <p className="muted">Group reviews by repository and give the reviewer house rules to enforce.</p>
      <form className="card row" onSubmit={create}>
        <label htmlFor="pname" className="skip-link">
          Project name
        </label>
        <input id="pname" type="text" placeholder="Project name, e.g. payments-service" value={name}
          onChange={(e) => setName(e.target.value)} style={{ flex: 1 }} required />
        <button className="btn btn-primary" disabled={!name.trim()}>
          Create project
        </button>
      </form>
      <ErrorAlert error={error} />
      <div style={{ marginTop: 16 }}>
        {projects?.length === 0 ? <div className="card empty">No projects yet.</div> : null}
        {(projects ?? []).map((p) => (
          <ProjectEditor key={p.id} project={p}
            onSaved={(np) => setProjects((ps) => (ps ?? []).map((x) => (x.id === np.id ? np : x)))} />
        ))}
      </div>
    </div>
  );
}

export default function ProjectsPage() {
  return (
    <RequireAuth>
      <Projects />
    </RequireAuth>
  );
}
