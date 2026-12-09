import { fetchStatus } from "./api";

export function StatusBadge() {
  const status = fetchStatus("api");
  return <span>{status}</span>;
}
