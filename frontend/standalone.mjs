import fs from "node:fs";
const source = (ext) =>
  fs.readFileSync(
    ".demo/assets/" +
      fs.readdirSync(".demo/assets").find((x) => x.endsWith("." + ext)),
    "utf8",
  );
const html = fs
  .readFileSync("index.html", "utf8")
  .replace("</head>", () => "<style>" + source("css") + "</style></head>")
  .replace(
    '<script type="module" src="/src/main.tsx"></script>',
    () =>
      '<script type="module">' +
      source("js").replaceAll("</script", "<\\/script") +
      "</script>",
  );
fs.writeFileSync("DataLens-demo.html", html);
