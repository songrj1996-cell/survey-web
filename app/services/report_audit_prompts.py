"""Select target-audit prompts by the published frozen contract."""
from copy import deepcopy

_UNSET=object()


def target_audit_prompts(protocol_contract, *, read_prompt=None, supplement_prompt=_UNSET):
    """Same C/B policy for a new report and a new revision; A stays frozen."""
    if read_prompt is None:
        from app.storage.prompts import _get_prompt_text
        read_prompt=_get_prompt_text
    from app.services.report_audit_registration import uses_item_acceptance,classification_rule
    prompts={'registration':read_prompt('audit_target_registration_system'),
        'supplement':read_prompt('audit_target_supplement_system') if supplement_prompt is _UNSET else deepcopy(supplement_prompt),
        'verifier':read_prompt('audit_target_verifier_system')}
    if uses_item_acceptance(protocol_contract):
        prompts['registration']=read_prompt('audit_target_registration_v132_system')
    if classification_rule(protocol_contract):
        prompts['registration']=read_prompt('audit_target_registration_v133_system')
        prompts['verifier']=read_prompt('audit_target_verifier_v133_system')
    if classification_rule(protocol_contract,'identity_registration'):
        prompts['registration']=read_prompt('audit_target_registration_v134_system')
        prompts['verifier']=read_prompt('audit_target_verifier_v134_system')
    if classification_rule(protocol_contract,'ranking_registration'):
        prompts['registration']=read_prompt('audit_target_registration_v135_system')
        prompts['verifier']=read_prompt('audit_target_verifier_v135_system')
    if classification_rule(protocol_contract,'range_evaluation'):
        prompts['registration']=read_prompt('audit_target_registration_v136_system')
        prompts['verifier']=read_prompt('audit_target_verifier_v136_system')
    return prompts
