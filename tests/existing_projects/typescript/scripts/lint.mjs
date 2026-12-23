// The style check of the project: no TypeScript line ends in a space, holds a tab or runs past 100
// characters. It prints each such line and exits 1.
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

const MAX_LENGTH = 100;
const problems = [];
for (const folder of ["src", "test"]) {
  for (const name of readdirSync(folder).filter((file) => file.endsWith(".ts"))) {
    const path = join(folder, name);
    readFileSync(path, "utf8")
      .split("\n")
      .forEach((line, index) => {
        if (/\s$/.test(line) || line.includes("\t") || line.length > MAX_LENGTH) {
          problems.push(`${path}:${index + 1}: a trailing space, a tab or more than ${MAX_LENGTH} characters`);
        }
      });
  }
}
for (const problem of problems) {
  console.log(problem);
}
process.exit(problems.length === 0 ? 0 : 1);
