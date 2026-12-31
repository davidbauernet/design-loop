import fs from "node:fs";
import path from "node:path";

const FRAME_ID = /^[a-z][a-z0-9-]{0,79}$/;
const QUESTION_KEY = /^[A-Za-z][A-Za-z0-9._-]{0,79}$/;
const NUMBER = /^-?(?:0|[1-9][0-9]*)$/;
const HELP = {
  "canvas.arrange": "canvas arrange FRAME_ID --x X --y Y",
  "design.submit": "design submit --file PROPOSAL.json",
  "prototype.submit": "prototype submit --file CANDIDATE.json",
  "clarification.ask": "clarification ask --file QUESTION.json",
  "clarification.answer": "clarification answer KEY --file RESOLUTION.json",
};

function readUTF8(file, limit) {
  const fd = fs.openSync(file, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW | fs.constants.O_NONBLOCK);
  try {
    const stat = fs.fstatSync(fd);
    if (!stat.isFile() || stat.nlink !== 1) throw new Error("Expected a regular JSON file");
    if (stat.size > limit) throw new Error("JSON file exceeds the byte limit");
    const bytes = Buffer.alloc(limit + 1);
    let length = 0;
    while (length < bytes.length) {
      const count = fs.readSync(fd, bytes, length, bytes.length - length, null);
      if (!count) break;
      length += count;
    }
    if (length > limit) throw new Error("JSON file exceeds the byte limit");
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes.subarray(0, length));
  } finally {
    fs.closeSync(fd);
  }
}

function readDocument(argv, limit) {
  if (argv.length !== 2 || argv[0] !== "--file") throw new Error("Expected --file PATH");
  const file = argv[1];
  if (file.length > 4096 || path.isAbsolute(file) || /[\u0000-\u001f\u007f\\]/.test(file) ||
      file.split("/").some(part => !part || part === "." || part === "..")) {
    throw new Error("Expected a relative file path within this workspace");
  }
  const expected = path.resolve(file);
  if (fs.realpathSync(expected) !== expected) throw new Error("Symbolic links are outside the workspace contract");
  const text = readUTF8(expected, limit);
  const document = JSON.parse(text);
  if (!document || Array.isArray(document) || typeof document !== "object") {
    throw new Error("Expected a JSON object");
  }
  // JSON strings contain no raw line breaks. Keep the content as received so
  // the controller can reject duplicates and decode numbers itself.
  return text.replace(/[\r\n]/g, "");
}

function findFrame(frames, id) {
  const frame = FRAME_ID.test(id ?? "") && frames.find(item => item.id === id);
  if (!frame) throw new Error("No matching frame in the approved canvas");
  return frame;
}

function arrangement(frames, argv) {
  if (argv.length !== 5) throw new Error("Expected canvas arrange FRAME_ID --x X --y Y");
  const [id, first, firstValue, second, secondValue] = argv;
  if (![first, second].includes("--x") || ![first, second].includes("--y")) {
    throw new Error("Expected exactly one --x and one --y");
  }
  const positions = {};
  for (const [axis, value] of [[first, firstValue], [second, secondValue]]) {
    const coordinate = Number(value);
    if (!NUMBER.test(value) || !Number.isSafeInteger(coordinate)) {
      throw new Error("Frame coordinates must be safe integers");
    }
    positions[axis.slice(2)] = coordinate;
  }
  return { frame_id: findFrame(frames, id).id, ...positions };
}

function main(packetPath, argv) {
  const packet = JSON.parse(readUTF8(packetPath, 1024 * 1024));
  const { canvas, request_limit: limit, schema } = packet;
  const allowed = new Set(schema.oneOf.map(variant => variant.properties.op.const));
  if (!argv.length || (argv.length === 1 && ["help", "--help", "-h"].includes(argv[0]))) {
    const commands = ["canvas list", "canvas inspect FRAME_ID", ...[...allowed].map(op => HELP[op]), "schema"];
    process.stdout.write(commands.map(command => `design-loop ${command}\n`).join(""));
    return;
  }
  if (argv.length === 1 && ["schema", "--schema"].includes(argv[0])) {
    process.stdout.write(JSON.stringify(schema) + "\n");
    return;
  }
  if (argv.at(-1) === "--json") argv.pop();
  const [group, action, ...args] = argv;
  const op = `${group}.${action}`;
  if (args.length === 1 && args[0] === "--help") {
    const local = { "canvas.list": "canvas list", "canvas.inspect": "canvas inspect FRAME_ID" };
    const usage = local[op] ?? (allowed.has(op) && HELP[op]);
    if (!usage) throw new Error("Operation outside the assigned job role");
    process.stdout.write(`design-loop ${usage}\n`);
    return;
  }
  if (op === "canvas.list" && args.length === 0) {
    process.stdout.write(JSON.stringify(canvas.frames) + "\n");
    return;
  }
  if (op === "canvas.inspect" && args.length === 1) {
    process.stdout.write(JSON.stringify(findFrame(canvas.frames, args[0])) + "\n");
    return;
  }
  if (!allowed.has(op)) throw new Error("Operation outside the assigned job role");
  let request;
  if (op === "canvas.arrange") {
    request = JSON.stringify(arrangement(canvas.frames, args));
  } else if (op === "clarification.answer") {
    const [key, ...flags] = args;
    if (!QUESTION_KEY.test(key ?? "")) throw new Error("Expected clarification key");
    request = `{"key":${JSON.stringify(key)},"document":${readDocument(flags, limit)}}`;
  } else {
    request = `{"document":${readDocument(args, limit)}}`;
  }
  const output = `{"version":1,"op":${JSON.stringify(op)},"args":${request}}\n`;
  if (Buffer.byteLength(output) > limit) throw new Error("Job request exceeds the byte limit");
  process.stdout.write(output);
}

try {
  main(process.argv[2], process.argv.slice(3));
} catch (error) {
  console.error(error.message);
  process.exitCode = 2;
}
