'use strict';
const {dgemm} = require('./blas.node');

exports.multiply = function ({size, seed, products}) {
  if (!Number.isInteger(size) || size < 1 || size > 4096 ||
      products !== 1) {
    throw new RangeError('Expected size 1..4096 and one product');
  }
  let state = seed >>> 0;
  function matrix() {
    const values = new Float64Array(size * size);
    for (let i = 0; i < values.length; i++) {
      state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
      values[i] = (state >>> 24) % 17;
    }
    return values;
  }
  const a = matrix();
  const b = matrix();
  const c = new Float64Array(size * size);
  dgemm(size, a, b, c);
  let checksum = 0;
  for (let i = 0; i < c.length; i++) checksum += c[i];
  return checksum;
};
