'use strict';
const math = require('mathjs');

// Integer operands keep both multiplication and checksum exact at the calibration size.
exports.multiply = function ({size, seed, products}) {
  let state = seed >>> 0;
  function matrix() {
    return Array.from({length: size}, () => Array.from({length: size}, () => {
      state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
      return (state >>> 24) % 17;
    }));
  }
  let checksum = 0;
  for (let i = 0; i < products; i++) {
    const product = math.multiply(matrix(), matrix());
    for (const row of product) for (const value of row) checksum += value;
  }
  return checksum;
};
