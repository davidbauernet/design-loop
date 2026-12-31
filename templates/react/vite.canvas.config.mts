import truecanvas from "truecanvas/vite";
import { defineConfig, type Plugin } from "vite";

function fixtureRoutes(): Plugin {
  return {
    name: "design-loop-fixture-routes",
    enforce: "pre",
    configureServer(server) {
      server.middlewares.use((request, response, next) => {
        const pathname = new URL(request.url ?? "/", "http://127.0.0.1").pathname;
        const allowed = request.method === "GET" && (
          ["/", "/truecanvas/Penny", "/@vite/client", "/reference/account.json"].includes(pathname) ||
          /^\/(src|\.truecanvas|\.generated|node_modules)\//.test(pathname)
        );
        if (allowed && !/%|\\/.test(pathname)) return next();
        response.writeHead(403).end("Outside fixture app scope");
      });
    },
  };
}

export default defineConfig({
  // The editor proof renders the baseline Penny fixture.
  define: { __PENNY_VERSION__: "1", __PENNY_FAULT__: '""' },
  plugins: [fixtureRoutes(), truecanvas()],
  server: {
    host: "127.0.0.1",
    hmr: false,
    strictPort: true,
    fs: { allow: [process.cwd()] },
  },
});
