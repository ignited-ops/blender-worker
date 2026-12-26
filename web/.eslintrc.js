/**
 * 沿用公司统一的 ESLint 规则集（@ctrip/trip-common-eslint-rules）。
 * @see https://eslint.org/docs/latest/use/configure/
 * @type {import('eslint').Linter.Config}
 */
module.exports = {
    root: true,
    ignorePatterns: ['node_modules/', 'build/', '.next/', 'static/', 'coverage/', 'nfes_serviceWorker/', 'collectFnInfo.js'],
    extends: [
        require.resolve('@ctrip/trip-common-eslint-rules/eslint/default'), // 默认运行环境 (浏览器 + Node.js)
        require.resolve('@ctrip/trip-common-eslint-rules/eslint/prettier'), // 由 Prettier 定义的风格
        require.resolve('@ctrip/trip-common-eslint-rules/eslint/comments'),
    ],
    parserOptions: {
        project: true, // 自动查询每个源文件最近的 tsconfig.json
        tsconfigRootDir: __dirname,
    },
    rules: {
        /**
         * 公司规则集默认不允许在代码里直接写中文（面向多语言站点，文案应来自多语言平台）。
         * 这个看板前端是只给内部用的中文工具，没有接多语言平台，所以在本项目里关掉这一条。
         * 以后如果要支持多语言，把文案挪到多语言平台后删掉这一行即可。
         */
        '@ctrip/ctrip/ascii-only': 'off',
    },
    env: {
        jest: true,
    },
};
