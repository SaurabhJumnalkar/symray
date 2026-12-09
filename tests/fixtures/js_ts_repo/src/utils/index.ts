export { formatId } from "../types";

export const sanitize = (raw: string): string => {
  if (!raw || raw.length === 0) {
    return "empty";
  }
  return raw.trim();
};
