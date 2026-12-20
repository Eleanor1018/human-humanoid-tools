import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// A separate graph keeps the app used by Electron and local WebUI byte-stable.
export default defineConfig({
  plugins: [react()],
  base: "./",
  publicDir: "remote-public",
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  build: {
    outDir: "../../remote/static",
    emptyOutDir: true,
    rolldownOptions: { input: fileURLToPath(new URL("./remote.html", import.meta.url)) },
  },
});
