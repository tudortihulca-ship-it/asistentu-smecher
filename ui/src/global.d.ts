import type { AceConfig } from "./api";

export {};

declare global {
  interface Window {
    ace?: {
      getConfig: () => Promise<AceConfig>;
    };
  }
}
