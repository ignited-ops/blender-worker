const path = require('path');

const mocks = path.join(__dirname, '__tests__', 'mocks');

module.exports = {
    testMatch: ['**/__tests__/**/*.(test|spec).(t|j)s?(x)'],
    collectCoverageFrom: ['pages/**/*.{ts,tsx}', 'components/**/*.{ts,tsx}', 'src/**/*.{ts,tsx}'],
    testEnvironmentOptions: {
        url: 'http://board.test',
    },
    transform: {
        '^.+\\.(js|jsx|ts|tsx)$': 'babel-jest',
    },
    moduleFileExtensions: ['js', 'jsx', 'ts', 'tsx', 'json'],
    moduleNameMapper: {
        '^.+\\.module\\.(css|less|scss)$': `${mocks}/cssModuleMock.js`,
        '^.+\\.(css|less|scss)$': `${mocks}/styleMock.js`,
        '^@/(.*)$': '<rootDir>/$1',
    },
    transformIgnorePatterns: ['[/\\\\]node_modules[/\\\\].+\\.(js|jsx|ts|tsx)$'],
    testEnvironment: 'jsdom',
    setupFilesAfterEnv: ['./jest.setup.js'],
};
