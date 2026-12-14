import { readFileSync } from "node:fs";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// The FastAPI server owns the app at /app and serves the built files from ui/dist.
// In development Vite runs on its own port, so /api and /media are forwarded to the server.
const target = process.env.CLIPGRID_DEV_TARGET || "http://127.0.0.1:8090";

export default defineConfig({
  plugins: [
    react(),
    tailwindcss(),
    {
      // Keep FastAPI's static paths in dist and the unbuilt desktop shortcut working.
      name: "clipgrid-static-paths",
      generateBundle() {
        for (const fileName of ["brand/favicon.svg", "assets/ascii.js"]) {
          const source = readFileSync(new URL(fileName, import.meta.url));
          this.emitFile({ type: "asset", fileName, source });
        }
        const source = readFileSync(new URL("./public/favicon.svg", import.meta.url));
        this.emitFile({ type: "asset", fileName: "assets/favicon.svg", source });
      },
      configureServer(server) {
        server.middlewares.use((req, _res, next) => {
          if (req.url?.split("?")[0] === "/assets/favicon.svg") req.url = "/favicon.svg";
          next();
        });
      },
    },
  ],
  base: "/",
  build: {
    outDir: "dist",
    emptyOutDir: true,
    // hls.mjs is a single bundled third-party module (578 kB minified) that
    // cannot be split further; it only loads when live playback starts, so
    // the limit sits just above it instead of masking smaller chunks.
    chunkSizeWarningLimit: 600,
    rolldownOptions: {
      output: {
        // Ensures extracted vendor chunks evaluate in the same order as unsplit code
        strictExecutionOrder: true,
        codeSplitting: {
          groups: [
            {
              // Primary culprit: isolate hls.js from LiveConsole
              name: "hls-vendor",
              test: /node_modules[\\/]hls\.js/,
              priority: 30,
            },
            {
              // Isolate icon library into its own cacheable chunk
              name: "ui-icons",
              test: /node_modules[\\/]lucide-react/,
              priority: 20,
            },
            {
              // Shared React runtime chunk so route chunks stay lean
              name: "react-vendor",
              test: /node_modules[\\/](react|react-dom|scheduler)[\\/]/,
              priority: 10,
            },
            {
              // Catch-all for remaining heavy shared dependencies
              name: "vendor-heavy",
              test: /node_modules[\\/]/,
              minSize: 100_000,
              priority: 5,
            },
          ],
        },
      },
    },
  },
  server: {
    proxy: {
      "/api": target,
      "/media": target,
      "/fonts": target,
      "/oauth": target,
    },
  },
});
