export function formatSalary(
  min: number | null,
  max: number | null,
  currency: string | null
): string | null {
  if (min === null && max === null) return null;
  const cur = currency ?? "";
  const fmt = (n: number) =>
    n >= 100000
      ? `${cur} ${(n / 100000).toFixed(n % 100000 === 0 ? 0 : 1)}L`.trim()
      : `${cur} ${n.toLocaleString("en-IN")}`.trim();
  if (min !== null && max !== null) return `${fmt(min)} – ${fmt(max)}`;
  if (min !== null) return `From ${fmt(min)}`;
  return `Up to ${fmt(max!)}`;
}

export function formatExperience(
  min: number | null,
  max: number | null
): string | null {
  if (min === null && max === null) return null;
  if (min === 0 && (max === null || max === 0)) return "Fresher friendly";
  if (min !== null && max !== null && min !== max)
    return `${min}–${max} years`;
  if (min !== null) return `${min}+ years`;
  return `Up to ${max} years`;
}

export function formatDate(iso: string | null): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  return d.toLocaleDateString("en-IN", {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

export function formatRemote(remote: string | null): string {
  switch (remote) {
    case "on-site":
      return "On-site";
    case "remote":
      return "Remote";
    case "hybrid":
      return "Hybrid";
    default:
      return remote ?? "";
  }
}

export function formatRole(role: string | null): string {
  switch (role) {
    case "full-time":
      return "Full-time";
    case "internship":
      return "Internship";
    case "contract":
      return "Contract";
    default:
      return role ?? "";
  }
}
