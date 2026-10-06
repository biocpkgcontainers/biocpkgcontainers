/** The URL when it is an https link to github.com, otherwise null. */
export function githubUrl(value: unknown): string | null {
  if (typeof value !== "string") {
    return null;
  }
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" || url.hostname !== "github.com" || url.username !== "" || url.password !== "") {
    return null;
  }
  return url.href;
}
