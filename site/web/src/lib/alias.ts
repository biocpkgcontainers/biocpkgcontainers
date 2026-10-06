import { SpecError, validateAlias } from "../../../src/shared/spec";

export type AliasField =
  | { status: "empty" }
  | { status: "valid"; alias: string }
  | { status: "invalid"; message: string };

/** The most specific reason a malformed alias fails, for messages shown while typing. */
function formatProblem(value: string): string | null {
  if (value.length < 3) {
    return "Use at least 3 characters.";
  }
  if (value.length > 40) {
    return "Use at most 40 characters.";
  }
  if (/[A-Z]/.test(value) && /^[a-z0-9-]*$/.test(value.toLowerCase())) {
    return "Use lowercase letters only.";
  }
  if (/[^a-z0-9-]/.test(value)) {
    return "Use only lowercase letters, digits and hyphens.";
  }
  if (value.startsWith("-") || value.endsWith("-")) {
    return "Start and end with a letter or digit.";
  }
  if (value.includes("--")) {
    return "Use single hyphens only.";
  }
  return null;
}

function sentence(message: string): string {
  const text = message.charAt(0).toUpperCase() + message.slice(1);
  return text.endsWith(".") ? text : `${text}.`;
}

/** Live state of the custom name field; validity is decided by the shared `validateAlias`. */
export function checkAlias(value: string): AliasField {
  if (value === "") {
    return { status: "empty" };
  }
  try {
    return { status: "valid", alias: validateAlias(value) };
  } catch (error) {
    if (!(error instanceof SpecError)) {
      throw error;
    }
    return { status: "invalid", message: formatProblem(value) ?? sentence(error.message) };
  }
}
