const config = require('@ctrip/trip-common-eslint-rules/prettier');

/**
 * @see https://prettier.io/docs/en/configuration#sharing-configurations
 * @type {import('prettier').Config}
 */
module.exports = {
    /**
     * 引用预设的配置
     */
    ...config,

    /**
     * (可选) 覆盖预设的格式化规则
     */
    // tabWidth: 2,
    bracketSpacing: true,

    /**
     * (可选) 启用第三方插件
     * 第三方插件模块需自行安装
     */
    plugins: [
        ...config.plugins,
        // '@ianvs/prettier-plugin-sort-imports', // 模块导入列表排序插件
        // 'prettier-plugin-multiline-arrays', // 数组换行插件
    ],

    /**
     * (可选) 在指定文件中使用额外的配置
     * @see https://prettier.io/docs/en/configuration#configuration-overrides
     */
    overrides: [
        ...config.overrides,
        {
            files: [
                '**/*.y?(a)ml',
            ],
            options: {
                tabWidth: 2,
            },
        },
    ],
};
