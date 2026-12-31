import { readFileSync } from "node:fs";
import { parseCanvas } from "truecanvas/core";

function parsePositions(source, frameIds) {
  const { frames } = parseCanvas("Penny", "Penny.canvas.tsx", source);
  if (frames.length !== frameIds.length) {
    throw new Error("Frame inventory changed");
  }

  const ranges = [];
  const positions = Object.create(null);
  for (const [index, frame] of frames.entries()) {
    const id = frameIds[index];
    if (frame.frameName !== id || frame.props.name?.kind !== "string") {
      throw new Error("Frame identity or order changed");
    }

    positions[id] = {};
    for (const axis of ["x", "y"]) {
      const attributes = frame.attrs.filter((attr) => attr.name === axis);
      const value = frame.props[axis];
      if (attributes.length !== 1 || value?.kind !== "number" || !Number.isSafeInteger(value.value)) {
        throw new Error(`Frame ${id} requires one integer ${axis} position`);
      }

      const [{ start, end }] = attributes;
      const literal = source.slice(start, end);
      const pattern = new RegExp(`^${axis}[ \\t]*=[ \\t]*\\{[ \\t]*(-?(?:0|[1-9]\\d*))[ \\t]*\\}$`);
      if (!pattern.test(literal)) {
        throw new Error(`Frame ${id} ${axis} position must be a decimal integer literal`);
      }
      positions[id][axis] = value.value;
      ranges.push({ start, end, axis });
    }
  }

  // Use the parser's source ranges so identical text in a child or comment is untouched.
  let remainder = source;
  for (const { start, end, axis } of ranges.sort((a, b) => b.start - a.start)) {
    remainder = remainder.slice(0, start) + `${axis}={0}` + remainder.slice(end);
  }
  return { positions, remainder };
}

try {
  const { emitted, edited, frameIds } = JSON.parse(readFileSync(0, "utf8"));
  const before = parsePositions(emitted, frameIds);
  const after = parsePositions(edited, frameIds);
  if (after.remainder !== before.remainder) {
    throw new Error("Canvas changes must be limited to frame positions");
  }
  process.stdout.write(JSON.stringify(after.positions));
} catch (error) {
  process.stderr.write(error instanceof Error ? error.message : "Invalid canvas edit");
  process.exitCode = 1;
}
