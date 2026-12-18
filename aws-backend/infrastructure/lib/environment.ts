/** The policy vocabulary and historical physical resource labels are separate. */
export function canonicalEnvironment(environment: string): "prod" | "dev" {
  if (environment === "prod" || environment === "production") {
    return "prod";
  }
  if (environment === "dev" || environment === "development") {
    return "dev";
  }
  throw new Error(`Unsupported deployment environment: ${environment}`);
}

export function physicalEnvironment(environment: string, historicalLabel?: string): string {
  const canonical = canonicalEnvironment(environment);
  const label = historicalLabel ?? (canonical === "prod" ? "production" : "dev");
  if (canonicalEnvironment(label) !== canonical) {
    throw new Error("Physical resource label does not match deployment environment");
  }
  return label;
}
