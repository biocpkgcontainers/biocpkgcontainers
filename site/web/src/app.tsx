import { useEffect, useRef } from "preact/hooks";
import { Footer, Header } from "./components/Layout";
import { Combo } from "./pages/Combo";
import { Home } from "./pages/Home";
import { NotFound } from "./pages/NotFound";
import { Request } from "./pages/Request";
import { parseRoute, useLocation, type Route } from "./router";

function routeKey(route: Route): string {
  return route.name === "combo" ? `combo:${route.id}` : route.name;
}

export function App() {
  const location = useLocation();
  const route = parseRoute(location.pathname);
  const key = routeKey(route);
  const first = useRef(true);

  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    document.getElementById("page-title")?.focus({ preventScroll: true });
  }, [key]);

  return (
    <>
      <a class="skip-link" href="#main">
        Skip to content
      </a>
      <Header route={route} />
      <main id="main" class="main" tabIndex={-1}>
        {route.name === "home" && <Home />}
        {route.name === "request" && <Request location={location} />}
        {route.name === "combo" && <Combo key={route.id} id={route.id} />}
        {route.name === "not-found" && <NotFound path={route.path} />}
      </main>
      <Footer />
    </>
  );
}
