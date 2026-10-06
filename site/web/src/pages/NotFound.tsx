import { EmptyState } from "../components/States";
import { useDocumentTitle } from "../hooks";
import { Link } from "../router";

export function NotFound({ path }: { path: string }) {
  useDocumentTitle("Page not found");
  return (
    <div class="wrap page-head not-found">
      <h1 id="page-title" tabIndex={-1}>
        Page not found
      </h1>
      <EmptyState
        title={`There is no page at ${path}`}
        action={
          <>
            <Link href="/" class="btn btn--primary">
              Find a package image
            </Link>
            <Link href="/request" class="btn btn--secondary">
              Request a combination
            </Link>
          </>
        }
      >
        <p>Status pages live at /c/ followed by a 16-character combination id.</p>
      </EmptyState>
    </div>
  );
}
