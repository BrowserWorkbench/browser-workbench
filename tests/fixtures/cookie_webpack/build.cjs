const path = require("path");
(async () => {
  for (const major of [5, 4]) {
    const webpack = require(major === 5 ? "webpack" : "webpack4");
    const options = {
      mode: "development",
      devtool: false,
      context: __dirname,
      entry: "./src/index" + major + ".js",
      output: {
        path: path.join(__dirname, "dist" + major),
        filename: "main.js",
        chunkFilename: "[name].js",
        publicPath: "/w" + major + "/",
        hashFunction: "sha256",
      },
      optimization: {
        minimize: false,
        ...(major === 5
          ? { moduleIds: "named", chunkIds: "named" }
          : { namedModules: true, namedChunks: true }),
      },
    };
    await new Promise((resolve, reject) =>
      webpack(options, (error, stats) => {
        if (error || stats.hasErrors()) reject(error || Error(stats.toString()));
        else {
          console.log("webpack " + major + " built");
          resolve();
        }
      })
    );
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 2;
});
