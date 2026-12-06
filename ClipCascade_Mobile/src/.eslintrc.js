module.exports = {
  root: true,
  extends: '@react-native',
  overrides: [
    {
      // These files are kept byte-for-byte identical with the server's browser
      // copies, so they rely on standard runtime globals instead of imports.
      files: ['BinaryProtocol.js', 'RelayRecipients.js'],
      env: {es2020: true, browser: true},
    },
  ],
};
