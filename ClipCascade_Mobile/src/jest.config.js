module.exports = {
  preset: 'react-native',
  setupFiles: ['./jest.setup.js'],
  // A few tests render the whole app with real timers; on a busy CI runner
  // they can pass the 5 s default without anything being wrong.
  testTimeout: 30000,
};
