import copy
import pytest
from main import api
from src.core.event_type import event_type
from src.dtos.log_entry_dto import log_entry_dto
from src.logics.api_server import api_server
from src.logics.handlers.nomenclature_handler import nomenclature_handler
from src.logics.log_service import log_service
from src.logics.observer import observer
from src.logics.recipe_post_processor import recipe_post_processor
from src.logics.storage_manager import storage_manager
from src.models.nomenclature_model import nomenclature_model
from src.models.range_model import range_model
from src.models.recipe_model import recipe_model
from src.models.recipe_row_model import recipe_row_model


@pytest.fixture
def isolated_post_processor(tmp_path):
    """
    Фикстура изоляции хранилища, списка наблюдателей, логгера и пост-процессора.
    """
    saved_handlers = list(observer.handlers)
    saved_log_service = api_server._log_service
    saved_post_processor = api_server._recipe_post_processor

    manager = storage_manager()
    snapshot = {key: copy.deepcopy(list(manager.collection(key))) for key in list(manager.data.keys())}

    observer.handlers.clear()
    log_file = tmp_path / "post_processor_test.log"
    logger = log_service(log_file_name=str(log_file), auto_register=True)
    processor = recipe_post_processor(manager, auto_register=True)
    api_server._log_service = logger
    api_server._recipe_post_processor = processor

    try:
        yield manager, logger, processor
    finally:
        logger.clear()
        for key, items in snapshot.items():
            manager.data[key] = list(items)
        api_server._log_service = saved_log_service
        api_server._recipe_post_processor = saved_post_processor
        observer.handlers.clear()
        observer.handlers.extend(saved_handlers)


@pytest.fixture
def isolated_api_client(isolated_post_processor):
    """
    Фикстура тестового HTTP-клиента API с изолированным состоянием пост-процессора и логов.
    """
    manager, logger, processor = isolated_post_processor
    with api.test_client() as test_client:
        yield test_client, manager, logger


def test_post_processor_removes_deleted_nomenclature_from_recipes_and_logs(isolated_post_processor):
    """
    Проверка очистки состава всех рецептов при удалении номенклатуры и логирования операции.
    """
    # Подготовка
    manager, logger, _ = isolated_post_processor
    nomenclatures = manager.collection(storage_manager.nomenclature_key())
    recipes = manager.collection(storage_manager.recipe_key())
    target_nom = next(
        n for n in nomenclatures
        if any(r.nomenclature and r.nomenclature.id == n.id for rec in recipes for r in rec.rows)
    )
    affected_before = [
        rec.id for rec in recipes
        if any(r.nomenclature and r.nomenclature.id == target_nom.id for r in rec.rows)
    ]
    handler = nomenclature_handler(manager)

    # Действие
    _, status_code = handler.delete(target_nom.id)

    # Проверки
    assert status_code == 204
    assert len(affected_before) >= 1
    for rec in manager.collection(storage_manager.recipe_key()):
        assert all(
            getattr(getattr(row, "nomenclature", None), "id", None) != target_nom.id
            for row in rec.rows
        )
    cleanup_entries = [e for e in logger.entries if e.event == event_type.recipe_cleanup()]
    assert len(cleanup_entries) == len(affected_before)
    assert all(target_nom.id in e.message for e in cleanup_entries)


def test_post_processor_logs_when_nomenclature_not_in_any_recipe(isolated_post_processor):
    """
    Проверка логирования проверки состава рецептов, если удаляемая номенклатура отсутствует в рецептах.
    """
    # Подготовка
    manager, logger, _ = isolated_post_processor
    groups = manager.collection(storage_manager.group_key())
    ranges = manager.collection(storage_manager.range_key())
    extra_nom = nomenclature_model.create("Тестовый соус", "Без рецептов", groups[0], ranges[0])
    manager.save(storage_manager.nomenclature_key(), extra_nom)
    recipes_count_before = [len(rec.rows) for rec in manager.collection(storage_manager.recipe_key())]
    handler = nomenclature_handler(manager)

    # Действие
    _, status_code = handler.delete(extra_nom.id)

    # Проверки
    assert status_code == 204
    recipes_count_after = [len(rec.rows) for rec in manager.collection(storage_manager.recipe_key())]
    assert recipes_count_after == recipes_count_before
    cleanup_entries = [e for e in logger.entries if e.event == event_type.recipe_cleanup()]
    assert len(cleanup_entries) == 1
    assert extra_nom.id in cleanup_entries[0].message


def test_post_processor_ignores_unrelated_events_and_invalid_params(isolated_post_processor):
    """
    Проверка фильтрации событий в recipe_post_processor: игнорирование иных событий и типов сущностей.
    """
    # Подготовка
    manager, logger, processor = isolated_post_processor
    recipes_before = [len(rec.rows) for rec in manager.collection(storage_manager.recipe_key())]
    nomenclatures = manager.collection(storage_manager.nomenclature_key())
    any_nom = nomenclatures[0]

    # Действие
    processor.handler(event_type.crud_create(), log_entry_dto(entity_type=nomenclature_model.__name__, entity_id=any_nom.id))
    processor.handler(event_type.crud_delete(), "invalid_non_dto_params")
    processor.handler(event_type.crud_delete(), log_entry_dto(entity_type=range_model.__name__, entity_id=any_nom.id))

    # Проверки
    recipes_after = [len(rec.rows) for rec in manager.collection(storage_manager.recipe_key())]
    assert recipes_after == recipes_before
    cleanup_entries = [e for e in logger.entries if e.event == event_type.recipe_cleanup()]
    assert len(cleanup_entries) == 0


def test_post_processor_api_get_recipes_delete_nomenclature_and_get_recipes(isolated_api_client):
    """
    Интеграционная проверка через API: GET /api/recipe -> DELETE /api/nomenclature/{id} -> GET /api/recipe.
    """
    # Подготовка
    client, manager, logger = isolated_api_client
    recipes_before = client.get("/api/recipe").json()
    first_recipe_with_rows = next(rec for rec in recipes_before if rec.get("rows"))
    target_row = first_recipe_with_rows["rows"][0]
    target_nom_id = target_row["nomenclature"]["id"]
    logger.clear()

    # Действие
    res_list_before = client.get("/api/recipe")
    res_delete = client.delete(f"/api/nomenclature/{target_nom_id}")
    res_list_after = client.get("/api/recipe")

    # Проверки
    assert res_list_before.status_code == 200
    assert res_delete.status_code == 204
    assert res_list_after.status_code == 200

    recipes_after = res_list_after.json()
    for rec in recipes_after:
        row_nom_ids = [r["nomenclature"]["id"] for r in rec.get("rows", []) if r.get("nomenclature")]
        assert target_nom_id not in row_nom_ids

    events = [entry.event for entry in logger.entries]
    assert event_type.web_request() in events
    assert event_type.crud_delete() in events
    assert event_type.recipe_cleanup() in events
