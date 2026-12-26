import { defineConfig } from "vitest/config";

// Tests are colocated in __tests__/ beside the code they cover (the template scaffold's
// convention; the centralized tests/ tree is a Python convention, deliberately not mirrored).
export default defineConfig({
  test: {
    environment: "node",
    include: ["src/**/__tests__/**/*.test.ts", "evals/**/__tests__/**/*.test.ts"],
  },
});
