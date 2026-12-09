/** Shared TypeScript contracts and base runner. */

export interface Runner {
  execute(task: string): string;
}

export enum Status {
  Ready = "ready",
  Done = "done",
}

export type RunnerConfig = {
  retries: number;
  strict: boolean;
};

export function formatId(id: string): string;
export function formatId(id: number): string;
export function formatId(id: string | number): string {
  if (typeof id === "number") {
    return `id-${id}`;
  }
  return id.trim().toLowerCase();
}

export class BaseRunner {
  private _label = "base";

  get label(): string {
    return this._label;
  }

  set label(value: string) {
    this._label = value;
  }

  protected tag(name: string): string {
    return formatId(name);
  }
}
