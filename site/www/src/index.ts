const APEX = "https://biocpkgcontainers.org";

export default {
  async fetch(request) {
    const { pathname, search } = new URL(request.url);
    return Response.redirect(`${APEX}${pathname}${search}`, 301);
  },
} satisfies ExportedHandler;
