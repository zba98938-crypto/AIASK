"""MCP registration for compliance_manager."""
from __future__ import annotations

from typing import Any
from ...utils import ok
from ...utils import fail
from ..manager_protocol import normalize_manager_payload
from akshare_mcp.services.execution.compliance import (
    MAX_SINGLE_ORDER_AMOUNT,
    MAX_SINGLE_ORDER_SHARES,
    MIN_LOT_SIZE,
    evaluate_order_compliance,
)


def register_compliance_manager(mcp):
    """注册合规管理器工具"""

    @mcp.tool()
    async def compliance_manager(action: str, params: dict | None = None, kwargs: Any = None):
        """合规管理器（统一 action + kwargs 协议）

        Args:
            action (str, required): 操作类型，可选 help/check_order/get_restrictions/check/check_trade/rules
            kwargs: 支持 structured ``params``、JSON 字符串 ``kwargs`` 或关键字参数，不同 action 所需参数:
                - help: 无需额外参数
                - check_order: code(str), direction(str, "buy"/"sell"), quantity(int), price(float)
                - get_restrictions: code(str, optional)
                - check / check_trade: code(str), direction(str), quantity(int)
                - rules: 无需额外参数（列出合规规则）

        Returns:
            dict: {"success": bool, "data": {...}, "error": str|None}

        Examples:
            # 查看帮助
            compliance_manager(action="help", kwargs="{}")
            # 检查订单合规
            compliance_manager(action="check_order", kwargs='{"code":"600519","direction":"buy","quantity":100,"price":1800}')
            # 获取交易限制
            compliance_manager(action="get_restrictions", kwargs='{"code":"600519"}')
            # 查看合规规则
            compliance_manager(action="rules", kwargs="{}")
        """
        try:
            kwargs = normalize_manager_payload(params=params, kwargs=kwargs)
            SUPPORTED_ACTIONS = {
                'check_order': '检查订单合规',
                'get_restrictions': '获取交易限制',
                'check': '检查订单合规（别名）',
                'check_trade': '检查交易合规（别名）',
                'rules': '获取合规规则',
                'help': '显示帮助信息',
            }

            if action == 'help':
                return ok({'supported_actions': SUPPORTED_ACTIONS})

            elif action in ['check_order', 'check', 'check_trade']:
                result = evaluate_order_compliance(
                    code=kwargs.get('code'),
                    direction=kwargs.get('direction'),
                    quantity_raw=kwargs.get('quantity'),
                    price_raw=kwargs.get('price'),
                )
                return ok(result)

            elif action == 'get_restrictions':
                code = kwargs.get('code')
                return ok({
                    'code': code,
                    'restrictions': {
                        'max_position_pct': 0.1,
                        'max_single_order_shares': MAX_SINGLE_ORDER_SHARES,
                        'max_single_order_amount': MAX_SINGLE_ORDER_AMOUNT,
                        'min_lot_size': MIN_LOT_SIZE,
                        'trading_allowed': True,
                        'trading_hours': '09:30-11:30, 13:00-15:00 (Asia/Shanghai)',
                    }
                })

            elif action == 'rules':
                return ok({
                    'rules': [
                        {'name': 'position_limit', 'description': '单只股票持仓不超过净资产10%'},
                        {'name': 'single_order_shares', 'description': f'单笔数量不超过 {MAX_SINGLE_ORDER_SHARES} 股'},
                        {'name': 'single_order_amount', 'description': f'单笔金额不超过 {MAX_SINGLE_ORDER_AMOUNT:.0f} 元'},
                        {'name': 'lot_size', 'description': f'买入数量建议为 {MIN_LOT_SIZE} 的整数倍'},
                        {'name': 'trading_hours', 'description': '只能在交易时间内下单（9:30-11:30, 13:00-15:00）'},
                        {'name': 'st_restriction', 'description': 'ST股票每日涨跌幅限制5%'},
                        {'name': 'suspended', 'description': '停牌股票不可交易'},
                        {'name': 'limit_up_down', 'description': '涨跌停股票限制交易'},
                    ]
                })

            else:
                return fail(f'Unknown action: {action}. Supported: {", ".join(SUPPORTED_ACTIONS.keys())}')
        except Exception as e:
            return fail(str(e))
