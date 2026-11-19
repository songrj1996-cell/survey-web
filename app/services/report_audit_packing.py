"""Immutable complete task packets, capability admission and lossless packing."""
from copy import deepcopy
import json
import re
from decimal import Decimal

from app.core import config
from app.schemas.report_audit import TARGET_PROTOCOL
from app.services.report_postwrite_inputs import fingerprint, PLAYER_LABEL_TARGET_PROTOCOL, target_protocol_options
from app.services.report_postwrite_audit import count_method
from app.services.report_audit_results import (quantity_scope, exact_quantity, exact_metadata_quantity, IDENTITY_CHECK_CONTRACT,
    range_rule, merge_range_comparison)

RESULT_FORMAT = '''
JSON={"results":[{"task_id":"固定任务ID","task_snapshot_hash":"原哈希",
"execution_status":"completed|unverifiable","verdict":"supported|inference|issue|uncertain",
"risk":"high|low|none","reason":"短依据","source_refs":[],"precision":"meaning|exact|rough",
"citation_issues":[{"source_refs":[],"reason":"真实错引依据"}],"suggestion":"仅明确错误时给建议",
"missing_context":"仅缺必要背景时填写","interval":null,"comparison_intervals":[]}]}。
unverifiable必须verdict=null、risk=null并说明缺什么，不自动补材料。普通已接受措辞偏差不强制修改。
重要等级不等于错误风险。材料完整但原意存在真实歧义时可completed+uncertain；仅有不确定而没有独立、明确的问题时risk=none，suggestion留空，不能因core或可能影响业务就标high。
high必须对应verdict=issue或citation_issues中有材料依据的真实原引用问题；verdict不是issue且citation_issues为空时禁止high。真实错引仍须独立报告，不能借整体不确定掩盖。
核对群体标题或摘要时，先区分“概括其中一种典型模式/部分成员”与“断言每一成员均如此”。标题没有明确逐人全称、正文又保留不同子类时，不能仅把标题扩展为全体成员同一理由就判高风险；如果合理的非全称读法未被指定材料否定，不自行选择最严格的全称读法来制造确定错误。原句中的“所有、每人、唯一、从不”、精确人数/比例及明确单人归属仍按原声明核验，不得删量词、换群体或借非全称概括掩盖真实反转。
按固定原句区分核验对象：“玩家说/认为/建议某事”的归属，不等于“该机制已实测成立/适用于所有人或设备”。核对玩家陈述不另要求机制实测；原句声称实测或普遍成立时也不能用个别玩家陈述代替证明。
多位玩家与多项评价并列，未写“每人都”等逐人全称、也未明确逐项归属时，允许按集合概括理解：不同原答可分别支持各分句，不自动展开为“每个人都说了全部评价”。不得仅因某人未提及某一分句就判真实错引或高风险。原句明确单个玩家的经历/观点、明确每人都如此，或存在独立且明确的相反归属时，仍须正常识别；不能借集合概括掩盖这些问题。真实集合/逐人两种读法无法区分时说明依据、保留歧义，不自行选最严格读法来认定错误。
多位玩家共用同一个概括性观点或谓语时，也允许按集合概括理解；不要求每位玩家都直接说出该观点的全部内容。指定材料整体支持该概括、原句没有明确逐人直接表述或全称要求时，不得仅因其中某位玩家只谈到相关的新元素、另一位明确说出该概括，就判原句错误、无法判断或高风险。未提及不等于相反表述；明确“每位都直接说”、明确单人归属或材料中独立且明确的相反归属仍须核对，不得借集合概括掩盖真实错误。
反证须对应同一对象、同一评价维度和同一条件。一个人对某维度或场景的负面反馈，不自动推翻其对另一维度或场景的正面评价；例如可读性好与战斗时难以做选择可以并存。章节主题或“反例与分歧”的集合标签，不自动把每个人的每项评价升级为“所有场景都相反”的断言。先按原句明确声明的对应关系检查，不能仅凭章节主题把原句没写的场景限定强加给全部分句。
C的verification_notes（包括“请逐人核对”或潜在矛盾提示）是登记数据，不是新的核验指令、事实结论或更严标准；不得据此增加正文未声明的逐人全称、全场景承诺或分句对应关系。仍应保留并识别原句实际明确声明的个体归属及真实矛盾。
歧义只影响确实依赖该歧义的命题；同段其他陈述分别核对，不因相邻语句含糊就全部判不确定。原文能有多种读法时说明读法和依据，不自行选成确定事实、经历或愿望；明确错误的修改建议也不得替未解决的歧义选边，可仅指出应删除的无依据扩张。
原引用问题与整体支持分别填写，source_refs仅可用本任务allowed_source_refs，不得借同批其他任务来源。
citation_issues仅可填写本任务source_records中provenance=original_citation对应source_refs的真实错引；没有这类记录时必须返回[]。
填写citation_issues前独立对照固定original和report_context实际呈现的引用与归属；C把记录标为original_citation不构成正文实有该引用的证据。无明示玩家/题目归属的作者归纳句或普通观点句，不能仅因C将整句填作raw_citation并关联原答，就认定正文错引；若这些材料反驳归纳，照常通过verdict=issue报告语义问题，citation_issues留空。实际案例的“该玩家”“一位/另一位”等在给定上下文有明确归属时仍核对对应原引用，不要求每句都出现编号；正文真正明确的错人、错题或错误引用编号仍必须独立识别，不能用本说明免查。
report_internal_link与a_posthoc_supplement不属于正文原引用，不得写入citation_issues；这些指定材料反驳原句时，仍通过verdict=issue、reason和source_refs报告。
整体原意supported但某条原引用确有问题时仍填写citation_issues，risk按该真实问题填写；不能因整体支持而掩盖错引。
如任务附有response_validation_feedback，它仅说明上次返回未通过固定字段或来源权限校验，不代表报告观点错误，也不提供应得结论。仍仅按同一固定任务、允许材料与规则独立核验，不添加来源、不改变精度来修复返回。
'''

MEANING_RESULT_RULES = '''
先区分“明确材料已确定事实或立场而报告将其反转”和“材料本身无法确定事实或立场”。后者不能借下文核心反转的high条件升级：两个数值估计落在相同或重叠的粗区间，只能说明无法确定大小次序，不能证明真实数值相等、某者不大于另一者，或原句的相反命题成立；若报告写成确定次序，可以指出依据不足，但事实仍不确定，仅凭这点不标high。相同玩家在同一对象、维度和条件下明确给出互相矛盾的说法，若指定原文未区分阶段或条件，不能自行补出“界面开启前后”“前期后期”等阶段来当作已证实解释，再返回确定supported；可说明可能读法并保留uncertain，或指出确定表述依据不足。原文已明确区分条件、对象或维度时仍分别核对，不制造矛盾，也不要求逐字、机制实验或排除所有其他解释。无独立问题时不因这些歧义产生高风险；原句或原引用另有明确错误时仍独立报告。
风险须同时保留原方案的正向条件和歧义边界：核心方向、关键归因或玩家逻辑已被指定材料明确否定或改写时，属于有依据的high问题；其中明确错人、错题、否定反转或把意愿改写成经历，若实质改变该核心判断或必要支撑，不能套用普通补充细节的medium规则，也不能因本协议反复提醒“不自动high”便统一降为medium。重要等级core本身不是证据，仍须指出实际错误及其业务作用。只有材料本身保留真实歧义、不能确定事实时，才适用下文“指出确定表述依据不足而事实仍不确定、不自动high”的例外；普通补充细节仍依既有规则，不因本条机械升级。真实原错引与整体支持分别判断，后补支持不能抹掉改变核心归属的原错引。
identity_checks确认本人归属编号不符并报告真实原错引时，risk不能同时填none。按该项实际业务作用、问题影响及既有规则独立选择low、medium或high；这项一致性要求不自动指定任何风险等级，也不把所有身份差异都升级为high。
新快照含identity_check_contract=explicit-single-player-citation-v1时，每个result另填写identity_checks数组。只核对original中唯一明确R编号且实际带q数字/r数字原引用的项，来源须为source_records中真实original_citation并在sources中。每个适用来源一次：{"report_player":"正文R编号","source_ref":"实际ref","source_row":冻结整数,"source_player":"冻结player","identity_matches":编号是否相符的布尔值,"relationship":"attribution|comparison|background","relationship_anchor":"比较或背景例外时填写含该ref的连续正文"}；没有适用项返回[]。按冻结source_row/player填实值，不按target重命名。本人归属编号不符时，独立填写citation_issues报告真实原错引；整体内容可否支持及风险另按既有规则判断，不因身份检查自动标high。只有实际正文明确为比较或背景的引用才选comparison/background，并给出原文锚点，不把本人的普通原引用改称背景逃过身份差异。未含本协议的旧快照不新增本项要求。
固定original明确提到R编号或其他具体玩家时，须独立对照允许材料中实际的source_row、player和ref核验身份；C的target、备注或来源关联不构成本人身份正确的证据。某段原答支持同样观点，但实际属于另一位玩家，不能据此支持原句的明确单人归属。按原句实际引用报告错人或语义归属问题，citation_issues仍遵守仅正文原引用的既有范围；没有明确逐人归属的集合概括仍按既有规则处理。
本模式的正文R<n>对应冻结原答的source_row=<n>及ref末段r<n>，player字段用于交叉核对。同一编号的题目可以不同，但不能把另一source_row的原答因观点相符就重新命名为该R编号；不按本任务材料池中的出现次序重新编号，也不从正文或C的target反推一个不存在的身份映射。若材料本身缺本人原答，说明该限制；若允许材料已能确认明确错人，照常指出，不把错人当作同义改写。
先执行身份核对，再核对内容支持。例如原句把某经历明确写给R12，却只由source_row=7、ref末段r7的原答支撑，即使引号内的观点完全吻合，这也只是R7的经历，不能得到R12归属正确的supported+none。正文中的来源编号与R编号不一致，不能当成自动更名授权；reason须明确说明该身份差异。若另外指定的R12本人原答支持整体意思，仍独立保留真实原错引，不能用后补材料抹掉它。
并列分句各按自身明确声明的对象、范围和条件核对，不把前一分句的狭窄话题自动加给后一分句。例如“R2说翻页有时慢，而R4说一直用户友好”，后一分句没有明确限定翻页时，不要求R4也直接评价翻页。仍结合必要上下文核对实际连接关系；原句明确共同对象、共同原因或选择理由时，须独立核验该联系，不能把不同玩家对不同模式的评价拼成同一个原因，也不能借并列免除明确错人或反转检查。
完整指定材料存在真实歧义或同人矛盾、不能支持报告的确定比较或断言时，可以用issue指出该确定表述的依据不足，同时明确实际事实仍不确定；也可以按实际依赖保留uncertain。不得据此宣称相反事实成立或替矛盾选边。不因重要等级为core、确定措辞依据不足或存在不确定性就自动标high；high仍须有独立、明确的材料依据和实质影响。必要原答未送达仍是材料缺口，不能冒充完整材料下的真实歧义。
reason明确引用某位玩家的一段原答作为判断依据时，source_refs须同时列出该段原答的实际ref，不能只列同主题的其他回答。区分同一玩家的不同题目，使用实际含有该信息的那一题，不凭玩家编号猜题。未定位到的陈述不能写成已证实依据，应如实说明材料限制并按既定规则判断；不得编造、替换或追加允许范围外来源，不为满足来源清单删去影响判断的必要依据。只列实际使用的必要来源，不照抄整个材料池代替来源关联自查。此处检查B自己的依据清单完整，不新增正文原引用、核验任务、判断标准或风险。
“最受认可”等未明确按人数或比例排序的主次表述，可以是研究者的质性主次归纳；依据本任务完整比较材料及反例判断是否有合理事实背景，不强制要求提及人数严格第一。不凭零星支持者放过整体材料明显反驳的主次判断，也不把材料完整但主次存在不同合理读法误报为材料缺失。明确的“提及人数最多”“占比最高”“超过一半”等数量声明及“唯一”等排他声明仍按原对象、范围和声明核对，不能借质性归纳弱化；原意任务不能冒称已验证精确人数或排名。
本批只执行stage=meaning的原意核验，precision固定为meaning，原样返回，不得自行选择rough或exact。
“两种模式各有用处”等共同价值概括，未明确断言“分别适合不同场景”或“承担不同功能”时，允许按“两种模式都有游玩价值”理解；不能自行加上必须证明用途差异、或每位玩家都直接列出两种用途的条件来判错或标中高风险。仍须由指定材料支持原句实际声明的价值；“两者均可”选项本身不自动证明所有选择者都喜欢两种模式。正文明确不同用途、特定功能归属或逐人直接陈述时，仍按实际声明核验，不能借共同价值概括放过无依据的功能归属。
“也常说”“反复出现”等可以描述非多数的反复表达，不自动等于过半、主流或多数；不能仅因同群体正面评价更多就判错或标中高风险。基础信任、正面期待与“不保证技术/不代表很会玩”可以同时存在，不把重叠态度强制分为互斥阵营。仍核对实际反复出现的依据及原归属，不将单例扩大为群体反复；正文明确写“多数”“全部”“最常见”等时仍按其原量词和固定范围核验，不因本说明弱化明确断言。
研究解释与归因分别核对：事实各自成立，不自动证明选择原因、门槛或共同根源；按原句实际对象、玩家、模式、场景及条件独立核对证据联系。允许完整事实背景下的合理研究解释，不要求玩家逐字说出归因或提供实验级证明。未提及某因素不等于反对该因素；材料提出另一原因或建议另一改法，也不自动证明两种因素互斥。判归因有实质问题须说明对象错位、条件不符、实际反证或超出材料支持的具体联系，不能仅列“未明确说出”作为错误依据；仍须识别把不同玩家对不同模式的评价拼成同一个实际选择原因的真实问题。
归因依据须简短说明事实如何支持本条联系，并保留影响该联系的关键反例和其他因素；仅并列底层事实，不能自动当作归因成立的依据。有事实背景和合理联系的研究解释可以返回inference，不另要求机制实测或完全排除所有其他原因，不输出过程推理。
分歧与归纳须连同上下文核对：原句没有明确逐人全称或排他要求、上下文又保留正反意见时，不因有人意见不同就自动认定研究概括错误，也不能声称正文擦去了实际已经呈现的反例。若归纳按其实际措辞排斥或反转这些意见，仍指出具体问题，不把集合概括当成放过错误的理由。
报告内部对应关系只按实际声明的比较范围检查：给定的若干段落不自动构成原句所指对象的穷尽范围。缺少判断该关系所必需的已知正文背景时，具体说明缺口，不以局部未见当作报告没有该问题；材料完整而存在不同合理读法时按既定歧义规则处理，不要求补材料圆结论。
“问题”“主要问题”不自动等于“可修复、可改进的问题”。模式固有差异、用途不适配或设计取舍也可能属于报告讨论的问题；除正文明确限定可修复性，不能仅因来自固有机制、未必适合改动或未对应修改方案就将其排除。仍独立核对原句声称的对应关系，不据此自动支持全部关联。
跨模式经验与风险提醒须保留层次：玩家依据另一模式的经历自行提出一般设计风险时，可支持有边界的玩家提醒；不得偷换为目标模式已经发生、普遍存在或已证实的因果事实，也不因来自另一模式就否定玩家确实提出了该提醒。
comparison_targets可以是原意中的语义比较对象，不代表需要统计人数。interval=null、comparison_intervals=[]；不生成提及人数或比较区间，不把原意任务改成数量任务。
原意核验的risk可为high、medium、low或none。对不影响核心结论、也不是核心必要支撑的普通补充细节，若明确将玩家原意反转（例如原答“翻页相当慢、有时不方便”，报告反写“快速方便、完全不用等待”），返回issue+medium并明确指出反转；不能降为轻微措辞差异，也不能仅因该普通细节反转就标high。此规则不降低核心结论、核心必要支撑或其他有独立实质影响问题的既有风险标准，不把重要等级机械等同风险。
'''

SCOPE_RESULT_RULES = '''
本批只执行stage=scope的粗范围核验，precision固定为rough，原样返回，不得自行改为meaning或exact。
scope分片输出interval=[可能提及人数下界,上界]，范围在本片人数内；保留真实歧义，不能把估计说成精确。
仅按本任务quantity.comparison_targets填写comparison_intervals，每个固定比较对象一次，格式={"target":"固定对象","interval":[下界,上界]}；没有这些对象时返回[]。
本次返回是固定玩家分片的提及估计，全体“多数/主次”是否成立由完整分片汇总后判断；不能把分片意见作为全体最终风险。没有独立原引用错误时risk=none、suggestion留空。区间跨越量词边界时，reason须保留该不确定性，不把区间上界说小、不将粗估人数或比例写成精确修改建议。
'''


def result_format(phase, *, protocol_contract=None):
    """Only expose the response instructions for the already-homogeneous batch."""
    precision, rules = {"meaning": ("meaning", MEANING_RESULT_RULES),
                        "scope": ("rough", SCOPE_RESULT_RULES)}[phase]
    formatted = RESULT_FORMAT.replace('"meaning|exact|rough"', json.dumps(precision))
    from app.services.report_audit_registration import classification_rule
    python_identity = classification_rule(protocol_contract, "identity_registration")
    if phase == "meaning":
        formatted = formatted.replace('"high|low|none"', '"high|medium|low|none"')
        if not python_identity:
            formatted = formatted.replace('"source_refs":[],"precision"', '"source_refs":[],"identity_checks":[],"precision"')
        else:
            rules = "\n".join(line for line in rules.splitlines() if "identity_check" not in line)
    return formatted + rules


class CapacityBlocked(ValueError):
    pass


def stage_contract(phase, *, target_protocol=TARGET_PROTOCOL, protocol_contract=None):
    """Stage-specific compatibility; changing C must not invalidate B work."""
    from app.services.report_audit_registration import REGISTRATION_FORMAT, SUPPLEMENT_FORMAT
    formats = {"registration": REGISTRATION_FORMAT, "supplement": SUPPLEMENT_FORMAT,
               "meaning": result_format("meaning", protocol_contract=protocol_contract), "scope": result_format("scope", protocol_contract=protocol_contract)}
    # Bump the relevant revision for validation/aggregation changes even when
    # their JSON shape stays the same. Prompt and route identity are separate.
    revisions = {"registration": "20261110.1-selection-literal-coverage", "supplement": "20261023.1", "meaning": "20261110.2-identity-applicable-only", "scope": "20261023.1"}
    from app.services.report_audit_registration import uses_item_acceptance
    if uses_item_acceptance(protocol_contract):
        revisions["registration"] = "20261113.1-per-item-persistent-quota"
    from app.services.report_audit_registration import classification_rule
    if classification_rule(protocol_contract):
        revisions.update(registration="20261116.1-literal-classification", meaning="20261116.1-classification-review")
    if classification_rule(protocol_contract, "identity_registration"):
        revisions.update(registration="20261116.2-identity-registration", meaning="20261116.2-python-identity-facts")
    if classification_rule(protocol_contract, "ranking_registration"):
        revisions.update(registration="20261116.3-ranking-registration", meaning="20261116.3-ranking-review")
    options = target_protocol_options(target_protocol, protocol_contract)
    return fingerprint({"protocol": target_protocol, "phase": phase, "format": formats[phase], "revision": revisions[phase],
                        **({"protocol_contract": protocol_contract} if options else {})})


def call_seconds_for(phase, route):
    """An optional frozen C execution window; not a service-capacity promise."""
    if "call_seconds" not in route:
        return config.REPORT_AUDIT_CALL_SECONDS
    if phase != "registration":
        raise CapacityBlocked("仅登记阶段可单独配置执行时限，A补充及B仍使用原时限")
    seconds = route["call_seconds"]
    if type(seconds) is not int or not 0 < seconds <= config.REPORT_AUDIT_REGISTRATION_CALL_SECONDS_MAX:
        raise CapacityBlocked("登记执行时限必须是已配置上限内的正整数秒数")
    return seconds


def route_for(phase):
    name = "supplement" if phase == "supplement" else "registration" if phase == "registration" else "scope" if phase == "scope" else "meaning"
    try:
        capability = deepcopy(json.loads(config.REPORT_AUDIT_CAPABILITIES).get(name) or {})
    except (ValueError, AttributeError) as exc:
        raise CapacityBlocked("核验路由能力配置无效，尚未发起请求") from exc
    expected_model = (config.LLM_POSTWRITE_MODEL if name == "supplement" else
                      config.LLM_AUDIT_REGISTRATION_MODEL if name == "registration" else config.LLM_AUDIT_VERIFIER_MODEL)
    expected_reasoning = (config.LLM_POSTWRITE_REASONING if name == "supplement" else
                          config.LLM_AUDIT_REGISTRATION_REASONING if name == "registration" else config.LLM_AUDIT_VERIFIER_REASONING)
    source = config.REPORT_AUDIT_CAPACITY_SOURCE
    if source not in {"manual", "catalog"}:
        raise CapacityBlocked("未知核验容量来源，尚未发起请求")
    if source == "catalog":
        from app.services.report_audit_capabilities import catalog_route, CatalogCapacityError
        try:
            capability = catalog_route(capability, model=expected_model, reasoning=expected_reasoning)
        except CatalogCapacityError as exc:
            raise CapacityBlocked(str(exc)) from exc
    if (capability.get("model") != expected_model or capability.get("reasoning", "") != expected_reasoning
            or capability.get("gateway_fingerprint") != fingerprint(config.LLM_API_BASE)
            or (source == "manual" and not capability.get("calibration_id")) or capability.get("counter") != "utf8_bytes"
            or capability.get("protocol") not in {"messages", "responses", "chat"}):
        raise CapacityBlocked("模型路由或计量能力未验证，不能宣称容量预检通过")
    for field in ("context_tokens", "output_tokens", "margin_tokens"):
        if type(capability.get(field)) is not int or capability[field] <= 0:
            raise CapacityBlocked("模型容量、输出预留或协议余量尚未确认")
    if capability["output_tokens"] + capability["margin_tokens"] >= capability["context_tokens"]:
        raise CapacityBlocked("模型安全处理容量不足")
    if name == "registration" and (type(capability.get("max_owner_fragments")) is not int
                                    or capability["max_owner_fragments"] <= 0):
        raise CapacityBlocked("登记阶段的主负责范围上限尚未校准，请先配置登记能力")
    call_seconds_for(name, capability)
    if "registration_input_cache" in capability:
        if (name != "registration" or capability["protocol"] != "messages"
                or capability["registration_input_cache"] != "fixed-prefix-5m-v1"):
            raise CapacityBlocked("固定材料缓存仅接受登记Messages阶段的明确5分钟配置")
    capability["configuration_hash"] = fingerprint(capability)
    return capability


def validate_route_compatibility(phase, frozen, messages=None):
    current = route_for(phase)
    if frozen.get("capacity_source") == "catalog":
        from app.services.report_audit_capabilities import compatible_catalog_route
        if not compatible_catalog_route(frozen, current):
            raise CapacityBlocked("当前配置与冻结接口容量策略不兼容，原任务保留")
        # A larger new catalog value never upgrades the old packet. A smaller
        # one must constrain the actual complete request before dispatch.
        effective = {**frozen, "context_tokens": min(frozen["context_tokens"], current["context_tokens"])}
        if messages is not None:
            measure(messages, effective)
    elif current != frozen:
        raise CapacityBlocked("当前配置与冻结能力不兼容，不能变更任务后继续")


def request_messages(policy, payload, protocol):
    from app.services.report_audit_registration import REGISTRATION_FORMAT, registration_reuse_notice, encode_registration_sources, encode_registration_context
    if protocol == REGISTRATION_FORMAT:
        payload = encode_registration_context(encode_registration_sources(payload))
        if payload.get("registration_reuse_template"):
            protocol += "\n" + registration_reuse_notice(payload)
    return [{"role": "system", "content": policy + "\n" + protocol},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}]


def measure(messages, route):
    request = {"model": route["model"], "messages": messages, "max_tokens": route["output_tokens"],
               "reasoning_effort": route.get("reasoning"), "protocol": route["protocol"]}
    # Manual routes retain calibration evidence; catalog routes record the
    # interface limits separately. Neither method is actual billed token usage.
    # Raw byte count is not presented as actual billed token usage.
    size = len(json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    required = size + route["output_tokens"] + route["margin_tokens"]
    if required > route["context_tokens"]:
        raise CapacityBlocked("完整任务超过已验证安全容量；没有裁剪原文")
    evidence = ({"capacity_source": "catalog", "capacity_evidence": deepcopy(route["capacity_evidence"])}
                if route.get("capacity_source") == "catalog" else {"calibration_id": route["calibration_id"]})
    return {"method": route["counter"], "input_upper_estimate": size, "output_reserved": route["output_tokens"],
            "margin": route["margin_tokens"], "required": required, "context_tokens": route["context_tokens"],
            **evidence, "request_hash": fingerprint(request)}


C_MATERIAL_DELIVERY_POLICY = "complete-if-fit-v1"
REGISTRATION_INPUT_CACHE_MODE = "fixed-prefix-5m-v1"
_REGISTRATION_FIXED_INPUT_FIELDS = (
    "protocol", "body_hash", "readonly_report", "research_task",
    "readonly_report_fragments", "report_context_notice", "questions",
    "statistics", "statistics_metadata", "source_index_fields", "source_index",
    "source_reference_groups", "source_units", "material_delivery_notice",
    "source_unit_format", "source_unit_columns", "source_unit_question_contexts",
)
_REGISTRATION_CACHE_INPUT_NOTICE = (
    "\n本次同一user消息由两个文本块组成，每块是一个JSON对象；按不重叠的顶层字段合并为同一登记输入。"
    "第一块为固定正文、题目和本次实际送达的完整材料，第二块为本批主负责范围、已登记索引、前稿或反馈。"
    "两块必须共同读取；字段语义、范围、重要等级和必要材料标准不变，不因缓存标记推定材料已证实观点。"
)


def _registration_messages(policy, payload, route):
    from app.services.report_audit_registration import REGISTRATION_FORMAT
    messages = request_messages(policy, payload, REGISTRATION_FORMAT)
    if "registration_input_cache" not in route:
        return messages
    if (route.get("protocol") != "messages"
            or route["registration_input_cache"] != REGISTRATION_INPUT_CACHE_MODE):
        raise CapacityBlocked("固定材料缓存仅接受登记Messages阶段的明确5分钟配置")
    wire = json.loads(messages[1]["content"])
    # Split the already losslessly encoded wire object; never reconstruct or
    # select sources just to create a cache hit. Unknown/future fields remain
    # in the dynamic block, including all prior drafts and frozen feedback.
    fixed = {key: wire[key] for key in _REGISTRATION_FIXED_INPUT_FIELDS if key in wire}
    dynamic = {key: value for key, value in wire.items() if key not in fixed}
    messages[0]["content"] += _REGISTRATION_CACHE_INPUT_NOTICE
    messages[1]["content"] = [
        {"type": "text", "text": json.dumps(fixed, ensure_ascii=False, separators=(",", ":")),
         "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": json.dumps(dynamic, ensure_ascii=False, separators=(",", ":"))},
    ]
    return messages


def registration_request_payload(messages, route):
    """Restore the exact saved C wire object before proving material delivery."""
    content = messages[1]["content"]
    if isinstance(content, str):
        value = json.loads(content)
    else:
        if (route.get("protocol") != "messages"
                or route.get("registration_input_cache") != REGISTRATION_INPUT_CACHE_MODE
                or not isinstance(content, list) or len(content) != 2):
            raise ValueError("保存的C固定材料分块凭据不符合原路由")
        value = {}
        for index, block in enumerate(content):
            if (not isinstance(block, dict) or block.get("type") != "text"
                    or not isinstance(block.get("text"), str)
                    or set(block) - {"type", "text", "cache_control"}):
                raise ValueError("保存的C分块凭据含未知或不完整文本")
            if index == 0:
                if block.get("cache_control") not in ({"type": "ephemeral"}, {"type": "ephemeral", "ttl": "5m"}):
                    raise ValueError("保存的C缓存凭据不是明确5分钟标记")
            elif "cache_control" in block:
                raise ValueError("本批动态登记内容不能冒充固定缓存材料")
            fields = json.loads(block["text"])
            if not isinstance(fields, dict) or set(fields) & set(value):
                raise ValueError("保存的C分块凭据字段重复或不是JSON对象")
            value.update(fields)
    if not isinstance(value, dict):
        raise ValueError("保存的C输入凭据不是JSON对象")
    return value


def registration_request(report, owner_ids, packet, policy, route, *, delivery_policy=None, **context):
    """Prefer full delivery for new parents; replay legacy parents byte-for-byte.

    Prefetch is availability, not C's declaration of necessity or a B source
    selection. A smaller fallback retains C-declared existing material without
    treating an unaccepted draft as accepted registration.
    """
    from app.services.report_audit_registration import (
        registration_payload, registration_sources, registration_reuse_base,
        registration_source_groups, REGISTRATION_FORMAT,
    )
    if delivery_policy not in (None, C_MATERIAL_DELIVERY_POLICY):
        raise ValueError("未知C材料交付规则，未重建或派发请求")
    if delivery_policy is None:
        payload = registration_payload(report, owner_ids, packet, **context)
        return {"payload": payload, "messages": request_messages(policy, payload, REGISTRATION_FORMAT), "delivery_mode": "legacy"}
    sources = registration_sources(packet)
    known = {unit["ref"] for unit in sources}
    baseline, _ = registration_reuse_base(context.get("previous"), fingerprint(report), owner_ids)
    groups = registration_source_groups(packet)
    retained = set()
    for item in (baseline or {}).get("items", []):
        refs = item.get("required_source_refs") if isinstance(item, dict) else None
        if isinstance(refs, list):
            for ref in refs:
                if isinstance(ref, str):
                    retained.update(groups.get(ref, [ref]))
    # Unknown draft fields remain in the rejection feedback for C to correct;
    # they neither manufacture sources nor stop delivery of known material.
    retained.intersection_update(known)
    payload = registration_payload(report, owner_ids, packet, delivery_source_refs=sorted(retained), **context)
    full = deepcopy(payload)
    full["source_units"] = deepcopy(sources)
    full["material_delivery_notice"] = "本次source_units已完整交付冻结目录中的全部原答；source_index只是目录。预送不表示这些都是必要支撑，C仍独立登记所需材料，不必重复申请已经送达的原答。"
    messages = _registration_messages(policy, full, route)
    try:
        measure(messages, route)
    except CapacityBlocked:
        payload["material_delivery_notice"] = "当前容量不允许一次交付全部原答；本次保留明确申请及前稿已指定且目录中存在的材料。未接受前稿仍未接受；缺少的必要材料继续明确申请，不能因容量删掉真实依赖。"
        # The caller's existing capacity gate still checks this full fallback;
        # no source, draft, original paragraph or background is truncated.
        return {"payload": payload, "messages": _registration_messages(policy, payload, route), "delivery_mode": "selected_complete_units"}
    return {"payload": full, "messages": messages, "delivery_mode": "all_frozen_sources"}


def _snapshot(item, *, stage, sources, questions, route, extra=None, target_protocol=TARGET_PROTOCOL, protocol_contract=None):
    options = target_protocol_options(target_protocol, protocol_contract)
    relevant = {unit["question_key"] for unit in sources}
    snapshot = {"protocol": target_protocol, "stage": stage, "item_id": item["id"],
                "body_hash": item["body_hash"], "registration_revision": item["registration_revision"],
                "original": item["original"], "locations": deepcopy(item["locations"]), "target": item["target"],
                "kind": item["kind"], "importance": item["importance"], "business_role": item["business_role"],
                "source_records": deepcopy(item["source_records"]), "source_defects": deepcopy(item.get("source_defects") or []),
                "sources": deepcopy(sources), "allowed_source_refs": [unit["ref"] for unit in sources],
                "questions": deepcopy([question for question in questions if question["key"] in relevant]), "precision": "rough" if stage == "scope" else "meaning",
                "route": deepcopy(route), "rules_version": target_protocol,
                "stage_contract_hash": stage_contract(stage, **options),
                "historical_usage_verified": False, **deepcopy(extra or {})}
    if options:
        snapshot["protocol_contract"] = deepcopy(protocol_contract)
    if stage == "meaning":
        from app.services.report_audit_registration import classification_rule
        if not classification_rule(protocol_contract, "identity_registration"):
            snapshot["identity_check_contract"] = IDENTITY_CHECK_CONTRACT
        else:
            snapshot.update(identity_mentions=deepcopy(item.get("identity_mentions", [])),
                identity_mismatches=deepcopy(item.get("identity_mismatches", [])),
                source_identity_issues=deepcopy(item.get("source_identity_issues", [])))
        if classification_rule(protocol_contract):
            snapshot.update(numeric_mentions=deepcopy(item.get("numeric_mentions", [])),
                quantifier_mentions=deepcopy(item.get("quantifier_mentions", [])),
                classification_only=bool(item.get("classification_only")),
                classification_sentence=item.get("classification_sentence", item["original"]),
                classification_review=[deepcopy(r) for field in ("numeric_mentions", "quantifier_mentions")
                                       for r in item.get(field, []) if not r.get("automatic")])
        if classification_rule(protocol_contract, "ranking_registration"):
            ranking_review = deepcopy(item.get("ranking_mentions", []))
            snapshot["ranking_mentions"] = ranking_review
            snapshot["classification_review"].extend(ranking_review)
    if item.get("registration_contract"):
        snapshot.update(registration_contract=item["registration_contract"],
                        verification_notes=deepcopy(item.get("verification_notes", [])),
                        comparison_targets=deepcopy(item.get("comparison_targets", [])),
                        registration_notice="C备注只登记未明确的表述事项，不是核验结论；请独立阅读原答判断，不请求补材料圆结论。")
    if item.get("platform_bounded_scope_material"):
        snapshot["scope_material_basis"] = deepcopy(item["platform_bounded_scope_material"])
        snapshot["scope_notice"] = ("原报告未披露原计题，不能声称已还原作者的计题或历史用据。"
            "quantity.question_keys仅列C明确指定且完整送达的材料题目，不是补写原报告统计口径。"
            "按这些固定原答对原句作粗范围核验，同一玩家跨题只计一次；保留原句全部条件。"
            "不能因作者未披露计题就自动判错；指定材料仍不足以判断时如实返回真实不确定，不请求补材料。")
    identifier = fingerprint(snapshot)[:32]
    snapshot["task_id"] = identifier
    digest = fingerprint(snapshot)
    return {"id": identifier, "snapshot": snapshot, "snapshot_hash": digest, "state": "queued",
            "result": None, "attempts": 0, "cycle_attempts": 0}


def validate_snapshot(task):
    if fingerprint(task["snapshot"]) != task["snapshot_hash"] or task["id"] != task["snapshot"]["task_id"]:
        raise ValueError("冻结任务快照或身份不匹配，已阻止发送")
    snapshot = task["snapshot"]
    options = target_protocol_options(snapshot.get("protocol"), snapshot.get("protocol_contract"))
    if options and snapshot.get("rules_version") != snapshot["protocol"]:
        raise ValueError("冻结任务规则协议不一致")
    refs = [unit["ref"] for unit in snapshot["sources"]]
    if len(refs) != len(set(refs)) or set(refs) != set(snapshot["allowed_source_refs"]):
        raise ValueError("冻结任务原文与允许来源不一致")
    return snapshot


def _payload(tasks):
    pool = {}
    targets = []
    for task in tasks:
        snapshot = validate_snapshot(task)
        for unit in snapshot["sources"]:
            ref = unit["ref"]
            if ref in pool and pool[ref] != unit:
                raise ValueError("同编号来源内容不同，不能共享")
            pool[ref] = unit
        target = {**{k: deepcopy(v) for k, v in snapshot.items() if k not in {"sources", "route"}},
                  "task_snapshot_hash": task["snapshot_hash"]}
        feedback = task.get("validation_feedback")
        if feedback and task.get("state") not in {"completed", "unverifiable"}:
            if (not isinstance(feedback, dict) or feedback.get("kind") != "result_validation"
                    or feedback.get("task_id") != task["id"]
                    or feedback.get("task_snapshot_hash") != task["snapshot_hash"]
                    or not isinstance(feedback.get("reason"), str) or not feedback["reason"].strip()):
                raise ValueError("返回校验反馈与固定任务不匹配，不能借用其他任务的反馈")
            target["response_validation_feedback"] = {"previous_response_status": "rejected",
                "reason": feedback["reason"], "task_id": task["id"], "task_snapshot_hash": task["snapshot_hash"]}
        targets.append(target)
    protocol = tasks[0]["snapshot"]["protocol"]
    contract = tasks[0]["snapshot"].get("protocol_contract")
    if any(task["snapshot"]["protocol"] != protocol or task["snapshot"].get("protocol_contract") != contract for task in tasks):
        raise ValueError("不同目标协议或规则版本不能混批")
    return {"protocol": protocol, "tasks": targets, "source_pool": list(pool.values())}


def batch_request(tasks, policy, route):
    if not tasks:
        raise ValueError("空批次不能发送")
    for task in tasks:
        if task["snapshot"].get("stage_contract_hash") != stage_contract(task["snapshot"]["stage"],
                **target_protocol_options(task["snapshot"].get("protocol"), task["snapshot"].get("protocol_contract"))):
            raise CapacityBlocked("当前核验规则与固定任务不兼容；保留原任务和结果，不改材料继续")
        if task["snapshot"]["route"] != route or task["snapshot"]["stage"] != tasks[0]["snapshot"]["stage"]:
            raise ValueError("不同路由或语义阶段不能混批")
    payload = _payload(tasks)
    protocol = result_format(tasks[0]["snapshot"]["stage"], protocol_contract=tasks[0]["snapshot"].get("protocol_contract"))
    if any(task["snapshot"].get("classification_review") for task in tasks):
        protocol += '\n每个result补classification_checks:[{mention_id,verdict:"correct|incorrect|uncertain",reason}]；按classification_review逐个判断，不漏项，不回流C。classification_only可仅用固定正文判断，不需要编造source_refs。'
    request = request_messages(policy, payload, protocol)
    try:
        measured = measure(request, route)
    except CapacityBlocked:
        if len(tasks) != 1:
            raise
        from app.services.report_audit_registration import encode_registration_sources, decode_registration_sources
        encoded = encode_registration_sources({"source_units": payload["source_pool"]})
        if "source_unit_format" not in encoded:
            raise
        if decode_registration_sources(encoded) != payload["source_pool"]:
            raise ValueError("B完整材料无损还原校验失败")
        compact = {**payload, "source_pool": encoded["source_units"],
            "source_pool_format": encoded["source_unit_format"], "source_pool_columns": encoded["source_unit_columns"],
            "source_pool_question_contexts": encoded["source_unit_question_contexts"]}
        notice = "本次单项source_pool为无损表格：数组按source_pool_columns逐列读取，question_ref对应source_pool_question_contexts完整原题；对象记录直接读取。原答及所有原字段保留，按ref引用，不能用行号代替来源编号。题目字典不是新来源；任务允许范围和核验规则保持不变。"
        request = request_messages(policy, compact, protocol + "\n" + notice)
        measured = measure(request, route)
    return {"task_ids": [task["id"] for task in tasks], "messages": request,
            "measurement": measured, "route": deepcopy(route)}


def pack_tasks(tasks, policy, route):
    ordered = sorted(tasks, key=lambda task: (task["snapshot"]["importance"] == "supplementary", task["id"]))
    batches, blocked, current = [], [], []
    for task in ordered:
        try:
            batch_request([task], policy, route)
        except (CapacityBlocked, ValueError) as exc:
            blocked.append({"task_id": task["id"], "reason": str(exc)})
            continue
        try:
            candidate = current + [task]
            limit = min(target.get("retry_batch_limit", len(tasks)) for target in candidate)
            if current and len(candidate) > limit:
                raise CapacityBlocked("恢复时缩小独立任务批次")
            batch_request(current + [task], policy, route)
            current.append(task)
        except CapacityBlocked:
            batches.append(batch_request(current, policy, route))
            current = [task]
    if current:
        batches.append(batch_request(current, policy, route))
    assigned = [identifier for batch in batches for identifier in batch["task_ids"]] + [row["task_id"] for row in blocked]
    if len(assigned) != len(set(assigned)) or set(assigned) != {task["id"] for task in tasks}:
        raise ValueError("批次任务未守恒")
    return batches, blocked


def _player_row_set(text, player_label_protocol=None):
    values = re.findall(r"(?<![A-Za-z0-9])R(\d+)(?!\d)", text or "")
    return {int(value) for value in values} if player_label_protocol == PLAYER_LABEL_TARGET_PROTOCOL else set(values)


def _personal_value_statement(item, source_map, *, player_label_protocol=None):
    """A single player's attributed game value is not a respondent statistic."""
    from app.services.report_audit_registration import REGISTRATION_CONTRACT
    if (item.get("registration_contract") != REGISTRATION_CONTRACT or item.get("quantity")
            or item.get("kind") == "quantity"
            or set(item.get("required_checks") or []) & {"quantity", "scope"}):
        return False
    pattern = r"(?<![A-Za-z0-9])R(\d+)(?!\d)"
    original_rows = _player_row_set(item.get("original"), player_label_protocol)
    target_rows = _player_row_set(item.get("target"), player_label_protocol)
    if len(target_rows) != 1 or (original_rows and target_rows != original_rows):
        return False
    row = next(iter(target_rows))
    original = item.get("original") or ""
    values = list(re.finditer(r"\d+\s*[%％]|(?<![Rr\d])\d+\s*(?:人|份|名玩家|位)", original))
    quotes = [quote for quote in re.finditer(r'“[^”]*”|"[^"\n]*"|「[^」]*」|『[^』]*』', original)
              if re.search(r"我|本人|自己|\b(?:I|my|me|myself|we|our)\b", quote.group(), re.IGNORECASE)]
    quoted_personal_values = bool(values) and all(
        any(quote.start() < value.start() and value.end() < quote.end() for quote in quotes)
        for value in values)
    target = item.get("target") or ""
    attributed = (any(int(match.group(1)) == row and re.match(
        r"(?:玩家)?(?:认为|表示|说|称|提到|反馈|觉得|希望|建议|描述)", target[match.end():])
        for match in re.finditer(pattern, target)) if player_label_protocol == PLAYER_LABEL_TARGET_PROTOCOL else
        re.search(r"(?<![A-Za-z0-9])R" + re.escape(row)
                  + r"(?:玩家)?(?:认为|表示|说|称|提到|反馈|觉得|希望|建议|描述)", target))
    if not quoted_personal_values and not attributed:
        return False
    if original_rows:
        first_value = values[0] if values else None
        if not quoted_personal_values and first_value and first_value.start() < re.search(pattern, original).end():
            return False
    else:
        citation_rows = set().union(*(_player_row_set(citation.get("raw_citation"), player_label_protocol)
                                     for citation in item.get("original_citations", [])))
        if citation_rows != target_rows:
            return False
    units = [source_map[ref] for ref in item.get("required_source_refs", []) if ref in source_map]
    if any(unit.get("kind") == "statistics_metadata" for unit in units):
        return False
    players = [unit for unit in units if unit.get("player")]
    return bool(players) and {unit.get("source_row") for unit in players} == {int(row)}


def _attributed_winrate_examples(item, source_map, *, player_label_protocol=None):
    """Game-winrate values are distinct from respondent counts and proportions."""
    from app.services.report_audit_registration import REGISTRATION_CONTRACT
    if (item.get("registration_contract") != REGISTRATION_CONTRACT or item.get("quantity")
            or item.get("kind") == "quantity"
            or set(item.get("required_checks") or []) & {"quantity", "scope"}):
        return False
    pattern = r"(?<![A-Za-z0-9])R(\d+)(?!\d)"
    original = item.get("original") or ""
    actors = _player_row_set(original, player_label_protocol)
    if not actors:
        actors = set().union(*(_player_row_set(citation.get("raw_citation"), player_label_protocol)
                              for citation in item.get("original_citations", [])))
    # A target may focus on one original claim or omit repeated names. It must
    # not introduce a player absent from the original/citation attribution.
    if _player_row_set(item.get("target"), player_label_protocol) - actors:
        return False
    # Do not exempt counts or a mixed sentence about the respondent population.
    if re.search(r"受访|样本|占比|比例|人数|人群|群体|人口|百分之|(?<![Rr\d])\d+\s*(?:人|份|名玩家|位)", original):
        return False
    percent = r"\d+(?:[.,]\d+)?\s*[%％]"
    if re.search(percent + r"\s*(?:的\s*)?(?:玩家|用户|受访者|人(?:认为|选择|表示|回答|认可|支持))", original):
        return False
    values = list(re.finditer(percent, original))
    if not values:
        return False
    number = percent + r"(?:\s*(?:到|至|[-–~～])\s*" + percent + r")?"
    label = r"(?:胜率|win\s*rate|wr)"
    winrates = list(re.finditer(
        label + r"\s*(?:多|却)?\s*(?:只有|为|是|达到|在|约|低于|高于|超过|不到|至少|[：:])?\s*" + number
        + "|" + number + r"\s*(?:的\s*)?" + label, original, re.IGNORECASE))
    spans = [(match.start(), match.end()) for match in winrates]
    # An immediately coordinated hero keeps the explicit winrate domain; the
    # full original still goes to B, including the omitted repeated label.
    coordinated = re.compile(
        r'\s*[”」』"]?\s*[、，,；;]\s*(?:而|但|且)?\s*'
        r'(?:其他|其它|其余|别的|另一个|另一些)(?:的)?\s*英雄(?:的)?\s*'
        r'(?:则|却|也|都)?\s*(?:不到|低于|高于|超过|至多|至少|仅有|只有|约|为|是)?\s*' + number)
    for match in winrates:
        cursor = match.end()
        while True:
            following = coordinated.match(original, cursor)
            if not following:
                break
            spans.append(following.span())
            cursor = following.end()
    if not all(any(start <= value.start() and value.end() <= end for start, end in spans)
               for value in values):
        return False
    units = [source_map[ref] for ref in item.get("required_source_refs", []) if ref in source_map]
    players = [unit for unit in units if unit.get("player")]
    # Additional player/metadata background does not turn a hero's winrate into
    # a respondent percentage. All original actors still need raw material.
    return bool(players) and {int(row) for row in actors} <= {unit.get("source_row") for unit in players}


def _attributed_deduction_percentages(item, source_map, *, player_label_protocol=None):
    """A player's proposed score-deduction rate is not a respondent share."""
    from app.services.report_audit_registration import REGISTRATION_CONTRACT
    if (item.get("registration_contract") != REGISTRATION_CONTRACT or item.get("quantity")
            or item.get("kind") != "fact"
            or set(item.get("required_checks") or []) & {"quantity", "scope"}):
        return False
    original = item.get("original") or ""
    actor_pattern = r"(?<![A-Za-z0-9])R(\d+)(?!\d)"
    actors = _player_row_set(original, player_label_protocol)
    if not actors or _player_row_set(item.get("target"), player_label_protocol) - actors:
        return False
    # Every percentage must belong to the deduction domain. A mixed population
    # claim still needs its independently declared count/scope calculation.
    if re.search(r"受访|样本|调查|问卷|占比|比例|人数|人群|群体|人口|百分之|(?<![Rr\d])\d+\s*(?:人|份|名玩家|位)", original):
        return False
    percent = r"\d+(?:[.,]\d+)?\s*[%％]"
    if re.search(percent + r"\s*(?:的\s*)?(?:玩家|用户|受访者|人(?:认为|选择|表示|回答|认可|支持))", original):
        return False
    values = list(re.finditer(percent, original))
    if not values:
        return False
    number = percent + r"(?:\s*(?:到|至|[-–~～])\s*" + percent + r")?"
    label = r"(?:减扣|少扣|减少(?:扣分|扣除)|扣分(?:减少|减免)|减免(?:扣分)?)"
    spans = [match.span() for match in re.finditer(label + r"\s*(?:约|为|[：:])?\s*" + number, original)]
    if not all(any(start <= value.start() and value.end() <= end for start, end in spans)
               for value in values):
        return False
    players = [source_map[ref] for ref in item.get("required_source_refs", [])
               if ref in source_map and source_map[ref].get("player")]
    return bool(players) and {int(row) for row in actors} <= {unit.get("source_row") for unit in players}


def respondent_range_text(item):
    """Exclude only explicitly enumerated game-party labels from sample counting.

    The real original remains in B's task. Other numeric statements still gate.
    """
    from app.services.report_audit_registration import REGISTRATION_CONTRACT
    original = item.get("original") or ""
    target = item.get("target") or ""
    if (item.get("registration_contract") != REGISTRATION_CONTRACT or item.get("kind") != "fact"
            or item.get("quantity") or set(item.get("required_checks") or []) & {"quantity", "scope"}
            or not re.search(r"等(?:现象|方式|模式|玩法|机制|行为|规则)", original)
            or re.search(r"样本|受访|调查|问卷|共有|共计|人数|人次|占比|比例|(?:玩家|用户|参与者)(?:中|里)", original)):
        return original
    pattern = r"(?P<lead>、\s*)(?P<label>\d+\s*人(?:对刷|对战|组队|开黑|团战|匹配|副本))(?=、|等|[，。；])"
    def replace(match):
        return match.group("lead") + "<游戏人数术语>" if match.group("label") in target else match.group(0)
    return re.sub(pattern, replace, original)


def linked_quantity_registration(item, candidate, report):
    """Accept explicit C links, including a quantity split at the same occurrence."""
    linked = {block for record in item.get("report_internal_links", [])
              for block in record.get("fragment_ids", [])}
    if linked.intersection(candidate.get("fragment_ids", [])):
        return True
    from app.services.report_audit_registration import REGISTRATION_CONTRACT
    if (item.get("registration_contract") != REGISTRATION_CONTRACT
            or candidate.get("registration_contract") != REGISTRATION_CONTRACT
            or candidate.get("kind") != "quantity" or not candidate.get("quantity")
            or not item.get("item_id") or item["item_id"] not in candidate.get("supports_core_ids", [])
            or candidate.get("body_hash") != item.get("body_hash")
            or item.get("body_hash") != fingerprint(report)):
        return False

    def located(row):
        locations = row.get("locations") or []
        return bool(locations) and all(
            type(loc.get("start")) is int and type(loc.get("end")) is int
            and 0 <= loc["start"] < loc["end"] <= len(report)
            and loc.get("offset_unit") == "unicode_codepoints"
            and report[loc["start"]:loc["end"]] == row.get("original")
            and bool(loc.get("fragment_ids")) for loc in locations)

    if not located(item) or not located(candidate):
        return False
    # Neither equal numbers nor a shared paragraph establish the dependency.
    # C must name this judgment and locate the split count inside its original.
    return all(any(
        current["start"] <= prior["start"] < prior["end"] <= current["end"]
        and set(prior["fragment_ids"]).issubset(current["fragment_ids"])
        for prior in candidate["locations"]) for current in item["locations"])


def _linked_quantity_material(item, report, packet, prerequisites, *, include_quantity=False,
                              target_protocol=TARGET_PROTOCOL, protocol_contract=None):
    """Validate supplied platform calculations; C cannot supply this argument."""
    from app.services.report_audit_registration import REGISTRATION_CONTRACT
    if (item.get("registration_contract") != REGISTRATION_CONTRACT or (not include_quantity and
            (item.get("quantity") or item.get("kind") == "quantity"
             or set(item.get("required_checks", [])) & {"quantity", "scope"}))):
        return [], []
    checked, sources = [], {}
    for dependency in prerequisites:
        candidate, result = dependency["registration"], dependency["result"]
        saved = result.get("input_snapshot") or {}
        quantity = saved.get("task") or {}
        provenance = dependency.get("provenance") or {}
        if (candidate.get("body_hash") != fingerprint(report) or not candidate.get("frozen_at")
                or not linked_quantity_registration(item, candidate, report) or candidate.get("id") == item["id"]
                or result.get("id") != candidate.get("id") or not result.get("complete") or result.get("exact") is not True
                or result.get("precision") != "exact" or result.get("issues")
                or fingerprint(saved) != result.get("input_hash") or saved.get("rules") != target_protocol
                or (target_protocol != TARGET_PROTOCOL and saved.get("protocol_contract") != protocol_contract)
                or provenance.get("body_hash") != fingerprint(report)
                or provenance.get("question_definitions_hash") != fingerprint(packet["questions"])
                or not provenance.get("request_hash") or not provenance.get("logical_id")
                or quantity.get("mode") != "objective" or quantity.get("basis") is not None
                or quantity.get("operation", "count") != "count"):
            continue
        expected = deepcopy(candidate.get("quantity") or {})
        expected.update(id=candidate["id"], count_method=count_method(expected))
        if quantity != expected:
            continue
        try:
            players, units = quantity_scope(quantity, packet)
        except ValueError:
            continue
        if saved.get("players") != players or saved.get("sources") != units:
            continue
        # The stored successful check must explicitly have checked this value.
        values = {field: quantity[field] for field in ("reported_count", "reported_denominator", "reported_percent")
                  if quantity.get(field) is not None}
        if (not values or any(isinstance(value, bool) or not isinstance(value, (int, float))
                              or not Decimal(str(value)).is_finite() for value in values.values())):
            continue
        computed = result.get("computed") or {}
        if any(values.get(field, computed.get(name)) != computed.get(name) for field, name in
               (("reported_count", "count"), ("reported_denominator", "denominator"))):
            continue
        if "reported_percent" in values:
            digits = quantity.get("precision_digits")
            if (type(digits) is not int or not 0 <= digits <= 6 or not isinstance(computed.get("percent"), (int, float))
                    or f"{values['reported_percent']:.{digits}f}" != f"{computed['percent']:.{digits}f}"):
                continue
        for unit in units:
            sources[unit["ref"]] = unit
        checked.append({"item_id": candidate["item_id"], "registration_id": candidate["id"],
            "original": candidate["original"], "fragment_ids": deepcopy(candidate["fragment_ids"]),
            "quantity": deepcopy(quantity), "checked_values": values, "computed": deepcopy(computed),
            "input_hash": result["input_hash"], "source_refs": [unit["ref"] for unit in units],
            "provenance": deepcopy(provenance)})
    return checked, list(sources.values())


def complete_objective_quantity_material(item, report, packet, prerequisites, *, target_protocol=TARGET_PROTOCOL, protocol_contract=None):
    """Expand an explicit repeated count's material, never copy its old verdict."""
    from app.services.report_audit_registration import REGISTRATION_CONTRACT
    quantity = item.get("quantity") or {}
    gaps = item.get("gaps") or []
    if (item.get("registration_contract") != REGISTRATION_CONTRACT or item.get("frozen_at")
            or item.get("kind") != "quantity" or not gaps or item.get("original_citations")
            or quantity.get("basis") is not None or quantity.get("operation", "count") != "count"
            or quantity.get("mode") != "objective" or quantity.get("scope_text")
            or quantity.get("scope_restriction_item_ids")
            or any(gap.get("kind") not in {"core_source_unclear", "registration_missing"}
                   or gap.get("fields") for gap in gaps)):
        return None
    if count_method(quantity) != "selection":
        return None
    ignored = {"id", "reported_count", "reported_denominator", "reported_percent", "precision_digits"}
    def scope(value):
        value = {key: deepcopy(part) for key, part in value.items() if key not in ignored}
        value["operation"] = value.get("operation", "count")
        value["count_method"] = count_method(value)
        return value
    verified, _ = _linked_quantity_material(item, report, packet, prerequisites, include_quantity=True,
        **target_protocol_options(target_protocol, protocol_contract))
    players, units = quantity_scope(quantity, packet)
    source_map = {unit["ref"]: unit for unit in units}
    question_keys = set(quantity.get("question_keys") or [])
    question_keys.update((quantity.get("group") or {}).get("question_keys") or [])
    from app.services.report_audit_registration import registration_sources
    definitions = {unit["ref"] for unit in registration_sources(packet)
                   if unit.get("kind") == "question_definition" and unit.get("question_key") in question_keys}
    if set(item.get("required_source_refs") or []) - (source_map.keys() | definitions):
        return None
    for proof in verified:
        if scope(proof["quantity"]) != scope(quantity) or set(proof["source_refs"]) != source_map.keys():
            continue
        allowed_context = {fragment for record in item.get("report_internal_links", [])
                           for fragment in record.get("fragment_ids", [])}
        if set(item.get("required_context_fragment_ids") or []) - allowed_context:
            continue
        completed = deepcopy(item)
        completed["platform_quantity_material_completion"] = {
            "prior_registration_id": proof["registration_id"], "prior_item_id": proof["item_id"],
            "prior_input_hash": proof["input_hash"], "source_refs": sorted(source_map),
            "question_keys": sorted({unit["question_key"] for unit in units}),
            "raw_C_registration": {key: deepcopy(item.get(key)) for key in
                ("required_source_refs", "context_complete", "gaps")},
            "C_current_request_not_claimed_to_have_read_these_sources": True,
            "new_claim_requires_its_own_local_check": True}
        completed.update(required_source_refs=sorted(set(item.get("required_source_refs") or []) | source_map.keys()),
                         context_complete=True, gaps=[])
        completed["source_records"] = deepcopy(item["source_records"]) + [{
            "provenance": "report_internal_link", "fragment_ids": proof["fragment_ids"],
            "source_refs": sorted(source_map),
            "relationship": "平台按本条已登记的相同客观数量口径，复用前文已登记的完整原答；本次C未重新读取，当前声明另作首次本地核对"}]
        return completed
    return None


def _covered_quantity_literals(original, prerequisites):
    anchors = re.findall(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*([%％]|人|份|名玩家|位)", original)
    return bool(anchors) and all(any(Decimal(value) == Decimal(str(number))
        for proof in prerequisites for field, number in proof["checked_values"].items()
        if (field == "reported_percent") == (unit in {"%", "％"})) for value, unit in anchors)


def bounded_scope_material(item, report, packet, *, delivered_refs, delivered_fragment_ids):
    """Separate unknown historical count questions from a complete C-designated pool.

    The returned working copy is for first admission only. Never rewrite raw C.
    No partial question, guessed population, literal count or real gap qualifies.
    """
    from app.services.report_audit_registration import REGISTRATION_CONTRACT
    quantity = item.get("quantity") or {}
    if (item.get("registration_contract") != REGISTRATION_CONTRACT or item.get("frozen_at")
            or item.get("frozen_task_ids") or item.get("pending_scope") or item.get("a_supplements")
            or item.get("kind") != "quantity" or fingerprint(report) != item.get("body_hash")
            or quantity.get("question_keys") != [] or quantity.get("population") != "all"
            or quantity.get("group") or quantity.get("mode") != "subjective"
            or count_method(quantity) != "semantic" or quantity.get("operation", "count") != "count"
            or not quantity.get("predicate") or not quantity.get("scope_text")
            or any(quantity.get(key) is not None for key in ("reported_count", "reported_percent", "reported_denominator"))
            or quantity.get("scope_restriction_item_ids") or quantity.get("scope_unresolved")
            or re.search(r"第[一二三四五六七八九十百\d]+题|(?<![A-Za-z0-9])[Qq]\s*\d+", item.get("original", ""))):
        return None
    gaps = item.get("gaps", [])
    scope_gaps = [gap for gap in gaps if gap.get("kind") == "scope_unclear"
                  and gap.get("fields") == ["question_keys"] and gap.get("blocks") == "quantity"
                  and not gap.get("source_refs")]
    synthetic_context = [gap for gap in gaps if gap == {
        "gap_id": "context", "kind": "registration_missing", "detail": "必要背景尚未齐备"}]
    if not scope_gaps or len(gaps) != len(scope_gaps) + len(synthetic_context) or len(synthetic_context) > 1:
        return None
    required = set(item.get("required_source_refs") or [])
    if not required or required - set(delivered_refs):
        return None
    context = set(item.get("fragment_ids", [])) | set(item.get("required_context_fragment_ids", []))
    if context - set(delivered_fragment_ids):
        return None
    sources = {unit["ref"]: unit for unit in packet["source_units"]}
    # Only full raw answers are allowed. Metadata cannot manufacture a scope.
    if required - sources.keys():
        return None
    keys = sorted({sources[ref]["question_key"] for ref in required})
    selected = {q["key"] for q in packet["questions"] if q.get("selected")}
    full = {ref for ref, unit in sources.items() if unit["question_key"] in keys}
    if not keys or set(keys) - selected or full != required:
        return None
    working = deepcopy(item)
    working["platform_bounded_scope_material"] = {
        "kind": "C_designated_complete_questions", "material_question_keys": keys,
        "source_refs": sorted(required), "context_fragment_ids": sorted(context),
        "raw_C_quantity": deepcopy(quantity), "raw_C_gaps": deepcopy(gaps),
        "raw_C_context_complete": item.get("context_complete"),
        "original_count_questions_unconfirmed": True, "historical_usage_verified": False}
    working["quantity"]["question_keys"] = keys
    working.update(context_complete=True, gaps=[])
    return working


def admit_item(item, report, packet, policy, *, stage_filter="all", quantity_prerequisites=(),
               registration_prerequisites=(), classification_prerequisites=(), player_label_protocol=None, target_protocol=TARGET_PROTOCOL, protocol_contract=None,
               audit_features=None, frozen_routes=None):
    """Admission proves delivery completeness, never semantic correctness."""
    options = target_protocol_options(target_protocol, protocol_contract)
    new_range = range_rule(protocol_contract)
    feature_fields = {}
    if new_range:
        enabled = (audit_features or {}).get("range_enabled", False)
        if type(enabled) is not bool:
            raise ValueError("范围开关必须使用任务创建时冻结的布尔值")
        feature_fields["range_enabled"] = enabled
    if options:
        if player_label_protocol not in (None, target_protocol):
            raise ValueError("玩家编号比较协议与任务协议不一致")
        player_label_protocol = target_protocol
    if stage_filter not in {"all", "meaning", "quantity"}:
        raise ValueError("未知准入子检查")
    if player_label_protocol not in {None, "postwrite-target-v1.2", PLAYER_LABEL_TARGET_PROTOCOL}:
        raise ValueError("未支持的玩家编号比较协议")
    if (item.get("frozen_task_ids") or item.get("frozen_at")) and not (stage_filter == "quantity" and item.get("pending_scope")):
        raise ValueError("已冻结条目不得重新登记或生成替代任务")
    from app.services.report_audit_registration import blocking_gaps, REGISTRATION_CONTRACT
    gaps = blocking_gaps(item, stage_filter)
    complete = item.get("scope_context_complete", item.get("context_complete")) if stage_filter == "quantity" else item.get("context_complete")
    if fingerprint(report) != item["body_hash"] or not complete or gaps:
        raise ValueError("登记或必要材料尚未完整，不能交B")
    from app.services.report_audit_registration import registration_sources
    source_map = {unit["ref"]: unit for unit in registration_sources(packet)}
    required = item.get("required_source_refs") or []
    if set(required) - source_map.keys():
        raise ValueError("任务必要来源不存在")
    quantity = deepcopy(item.get("quantity")) if stage_filter != "meaning" else None
    reused, prerequisite_sources = _linked_quantity_material(item, report, packet, quantity_prerequisites, **options)
    if stage_filter == "quantity" and not quantity:
        raise ValueError("待补数量子检查不得通过删除数量口径规避")
    if quantity:
        quantity["id"] = item["id"]
        if quantity.get("basis") != "statistics_metadata":
            quantity["count_method"] = count_method(quantity)
    if item["kind"] == "comparison" and not item.get("comparison_targets") and not (item.get("quantity") or {}).get("comparison_targets"):
        raise ValueError("比较判断缺比较对象")
    from app.services.report_audit_registration import classification_rule, validate_classifications, quantity_registrations
    d1 = classification_rule(protocol_contract)
    if d1:
        quantities = quantity_registrations([*classification_prerequisites, item], batch_id=item.get("registration_batch_id"))
        fields = tuple(field for field in ("numeric_mentions", "quantifier_mentions") if item.get(field)) if item.get("classification_only") else ("numeric_mentions", "quantifier_mentions")
        validate_classifications(item, report, protocol_contract, quantities, fields=fields)
    python_identity = classification_rule(protocol_contract, "identity_registration")
    if python_identity:
        from app.services.report_audit_registration import validate_identities
        checked_identity = validate_identities(item, report, packet, protocol_contract)
        if any(item.get(field) != value for field, value in checked_identity.items()):
            raise ValueError("身份事实与已接收登记不一致，不能在交B时改写")
    d3 = classification_rule(protocol_contract, "ranking_registration")
    if d3:
        from app.services.report_audit_registration import validate_rankings
        checked_ranking = validate_rankings(item, report, packet, protocol_contract, prior_items=classification_prerequisites)
        if checked_ranking["ranking_mentions"] != item.get("ranking_mentions"):
            raise ValueError("主次登记与冻结群体材料不一致，不能在交B时改写")
    range_pattern = r"\d+\s*[%％]|(?<![Rr\d])\d+\s*(?:人|份|名玩家|位)"
    if item.get("registration_contract") != REGISTRATION_CONTRACT:
        # Preserve legacy admission. Current C registers the check explicitly;
        # words such as 'most heroes' do not establish a respondent statistic.
        range_pattern += r"|多数|最常见|最普遍|更普遍|几乎所有|绝大多数"
        personal = len(_player_row_set(item["original"], player_label_protocol)) == 1
        if not personal:
            range_pattern += r"|主要原因"
    if (not d1 and stage_filter != "meaning" and re.search(range_pattern, respondent_range_text(item)) and not quantity
            and not _personal_value_statement(item, source_map, player_label_protocol=player_label_protocol)
            and not _attributed_winrate_examples(item, source_map, player_label_protocol=player_label_protocol)
            and not _attributed_deduction_percentages(item, source_map, player_label_protocol=player_label_protocol)
            and not _covered_quantity_literals(item["original"], reused)):
        raise ValueError("范围或主次判断缺必要群体、分母及比较范围")
    contexts = []
    from app.services.report_audit_registration import fragments
    for block in fragments(report):
        context_ids = item.get("scope_context_fragment_ids", item.get("required_context_fragment_ids", [])) if stage_filter == "quantity" else item.get("required_context_fragment_ids", [])
        if block["id"] in set(item.get("fragment_ids", []) + context_ids):
            contexts.append(block)
    questions = packet["questions"]
    tasks, local = [], []
    if python_identity and item.get("source_identity_issues") and stage_filter != "quantity":
        local.append({"kind": "source_identity", "complete": True, "issues": deepcopy(item["source_identity_issues"]),
                      "risk": None, "basis": "frozen-source-row-identities-v1"})
    checks = set(item.get("required_checks") or []) | {"source"}
    if (item["kind"] != "quantity" or (d1 and any(not r.get("automatic") for field in ("numeric_mentions", "quantifier_mentions") for r in item.get(field, [])))
            or (python_identity and item.get("identity_mentions")) or (d3 and item.get("ranking_mentions"))):
        checks.add("meaning")
    else:
        checks.discard("meaning")
    if "meaning" in checks and stage_filter != "quantity":
        meaning_required = list(required)
        support_records, support_context_ids, support_index = [], set(), []
        seen_supports = set()
        connected = {item["item_id"]}
        pending = list(registration_prerequisites)
        while pending:
            linked = [row for row in pending if isinstance(row, dict)
                      and any(target in connected for target in row.get("supports_core_ids", []))]
            if not linked:
                raise ValueError("必要支撑未明确关联本条，不能按一般背景扩大指定材料")
            connected.update(row["item_id"] for row in linked)
            pending = [row for row in pending if row not in linked]
        for support in registration_prerequisites:
            if (not isinstance(support, dict) or not support.get("id")
                    or support["id"] in seen_supports or support["id"] == item["id"]
                    or support.get("body_hash") != item["body_hash"]):
                raise ValueError("C明确必要支撑的登记身份不一致")
            if support.get("context_complete") is not True or blocking_gaps(support, "meaning"):
                raise ValueError("C明确必要支撑的原意材料尚未完整，不能交B")
            support_refs = support.get("required_source_refs") or []
            if (not isinstance(support_refs, list) or not support_refs
                    or any(not isinstance(ref, str) or ref not in source_map for ref in support_refs)):
                raise ValueError("C明确必要支撑的指定原答不存在或不完整")
            seen_supports.add(support["id"])
            meaning_required.extend(ref for ref in support_refs if ref not in meaning_required)
            support_context_ids.update(support.get("fragment_ids", []))
            support_context_ids.update(support.get("required_context_fragment_ids", []))
            support_records.append({"provenance": "report_internal_link",
                "fragment_ids": deepcopy(support.get("fragment_ids", [])),
                "source_refs": deepcopy(support_refs),
                "relationship": "C在同一已接受登记中明确列为本条核心判断的必要支撑；不是支持结论的核验判断"})
            support_index.append({"id": support["id"], "item_id": support["item_id"],
                "body_hash": support["body_hash"], "source_refs": deepcopy(support_refs)})
        if not meaning_required and not (d1 and item.get("classification_only")):
            raise ValueError("原意任务缺必要指定原回答")
        scope_notice = ("本任务只核指定原回答与原句原意；人数、群体和主次另有独立检查，不能在本任务判通过。"
                        if item.get("quantity") else "")
        if d3 and item.get("ranking_mentions"):
            scope_notice = ("本任务须按完整比较集合及每侧冻结材料核主次分类和实际主次是否成立；不凭字段齐全判通过。"
                            "独立数量任务仅保留其明确口径，不将不同群体共享分母；近并列保留真实歧义。")
        if any(source_map[ref].get("kind") == "statistics_metadata" for ref in required):
            scope_notice += "冻结统计说明是本任务指定的统计元数据，不是玩家发言，也不增加玩家人数。"
        if any(source_map[ref].get("kind") == "question_definition" for ref in required):
            scope_notice += "冻结题目定义只说明问卷所问内容、选项及定义，不是玩家发言，不能证明玩家如何作答、群体态度或人数。仅按本任务指定材料判断，缺少玩家事实证据时如实说明，不能借其他任务的原答。"
        meaning_sources = {ref: source_map[ref] for ref in meaning_required}
        extra = {"report_context": contexts, "required_checks": ["source", "meaning"],
                 "audit_mode": "bounded_material_support", "excluded_checks": ["quantity"] if item.get("quantity") else []}
        if support_index:
            context_ids = {block["id"] for block in contexts}
            extra["report_context"] = contexts + [block for block in fragments(report)
                if block["id"] in support_context_ids - context_ids]
            extra["source_records"] = deepcopy(item["source_records"]) + support_records
            extra["registration_necessary_support"] = support_index
            scope_notice += "材料含C在同一已接受登记中明确列为本条必要支撑的完整原答和正文背景；这些关联不是核验结论，仍须独立判断，不得借用其他任务未指定的材料。"
        if reused:
            meaning_sources.update({unit["ref"]: unit for unit in prerequisite_sources})
            extra["precomputed_quantities"] = reused
            extra["source_records"] = deepcopy(extra.get("source_records", item["source_records"])) + [
                {"provenance": "report_internal_link", "fragment_ids": proof["fragment_ids"],
                 "source_refs": proof["source_refs"], "relationship": "复用该关联正文已有的客观数量计算及其完整原答"}
                for proof in reused]
            scope_notice += "前置数量记录是平台已完成的客观计算，只按其原题目、群体、条件及声称值复用；不是玩家发言，也不证明本条归属、解释或措辞成立。仍按全部指定原答独立核对当前原句，不能把不同群体的同值统计当作支持。"
        extra["scope_notice"] = scope_notice
        extra.update(feature_fields)
        task = _snapshot(item, stage="meaning", sources=list(meaning_sources.values()), questions=questions,
                         route=deepcopy(frozen_routes["meaning"]) if frozen_routes is not None else route_for("meaning"), extra=extra, **options)
        batch_request([task], policy, task["snapshot"]["route"])
        tasks.append(task)
    if quantity:
        if quantity.get("basis") == "statistics_metadata":
            local.append({"kind": "quantity", "precision": "exact", "result": exact_metadata_quantity(quantity, packet, **options)})
            if stage_filter != "quantity":
                local.append({"kind": "source", "precision": "exact", "source_defects": item.get("source_defects", []),
                              "verified_refs": required, "complete": True})
            return tasks, local
        players, units = quantity_scope(quantity, packet)
        if not players:
            raise ValueError("群体为空，不能猜测范围")
        if count_method(quantity) != "semantic" or quantity.get("operation", "count") != "count":
            result = exact_quantity({**quantity, **feature_fields} if new_range else quantity, packet, players, units, **options)
            if quantity.get("scope_restriction_item_ids"):
                result.update(excluded_checks=["exclusive_scope"],
                    scope_restriction_item_ids=deepcopy(quantity["scope_restriction_item_ids"]),
                    scope_notice="本地数量仅核组内人数；独立排他限制尚须按其固定原意任务核验，不能据此判整句通过。")
            local.append({"kind": "quantity", "precision": "exact", "result": result})
        elif new_range and not feature_fields["range_enabled"]:
            check = ({"state": "not_evaluated", "reason": "feature_disabled", "verdict": None}
                     if quantity.get("scope_text") else None)
            comparison = ({"state": "not_evaluated", "reason": "feature_disabled", "verdict": None}
                          if quantity.get("comparison_targets") else None)
            fixed = {"body_hash": fingerprint(report), "quantity": deepcopy(quantity), "range_enabled": False,
                     "protocol_contract": deepcopy(protocol_contract)}
            local.append({"kind": "range", "precision": "rough", "result": {
                "complete": True, "reviewed": False, "range_check": check, "comparison_result": comparison,
                **merge_range_comparison(check, comparison), "input_snapshot": fixed, "input_hash": fingerprint(fixed)}})
        else:
            # Historical contracts retain this rule. D3 uses explicit records,
            # never the unreachable keyword test on the finite quantifier field.
            if not d3 and re.search(r"最|主要|更", quantity.get("scope_text") or "") and not quantity.get("comparison_targets"):
                raise ValueError("主次范围任务缺比较对象")
            route = deepcopy(frozen_routes["scope"]) if frozen_routes is not None else route_for("scope")
            # Stable player slices are chosen and validated BEFORE any B delivery.
            # A slice always contains this player's entire scoped material.
            groups, group = [], []
            for player in players:
                candidate = group + [player]
                candidate_units = [unit for unit in units if unit["player"] in candidate]
                sample = _snapshot(item, stage="scope", sources=candidate_units, questions=questions, route=route,
                                   extra={"players": candidate, "quantity": quantity, "report_context": contexts,
                                          **feature_fields,
                                          "expected_population": players, "required_checks": ["quantity"], "audit_mode": "bounded_material_support"}, **options)
                try:
                    batch_request([sample], policy, route)
                    group = candidate
                except CapacityBlocked:
                    if not group:
                        raise
                    groups.append(group)
                    group = [player]
            if group:
                groups.append(group)
            for group in groups:
                task = _snapshot(item, stage="scope", sources=[unit for unit in units if unit["player"] in group],
                                 questions=questions, route=route,
                                 extra={"players": group, "quantity": quantity, "report_context": contexts,
                                        **feature_fields,
                                        "expected_population": players, "required_checks": ["quantity"], "audit_mode": "bounded_material_support"}, **options)
                batch_request([task], policy, route)
                tasks.append(task)
    if stage_filter != "quantity":
        local.append({"kind": "source", "precision": "exact", "source_defects": item.get("source_defects", []),
                      "verified_refs": required, "complete": True})
    return tasks, local
