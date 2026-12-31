import { defineConfig } from "vite";

const version = process.env.PENNY_VERSION ?? "1";
const fault = process.env.PENNY_FAULT ?? "";

if (!["1", "2", "3"].includes(version) || !["", "displacement"].includes(fault)) {
  throw new Error("Unknown Penny design version or fixture fault.");
}

export default defineConfig({
  define: {
    __PENNY_VERSION__: JSON.stringify(Number(version)),
    __PENNY_FAULT__: JSON.stringify(fault),
  },
  build: { assetsInlineLimit: 0 },
});
