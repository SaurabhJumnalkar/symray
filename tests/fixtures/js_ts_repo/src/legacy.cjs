const { sanitize } = require("./utils");

function legacyRun(input) {
  return sanitize(input);
}

module.exports = { legacyRun };
