#include <iostream>
#include <stdexcept>
#include <string>

#include "../src/LolHbtEditAccess.h"
#include "odb/db.h"
#include "utl/Logger.h"

namespace {

bool isHbt(const odb::dbInst* inst)
{
  return std::string(inst->getMaster()->getConstName()).find("HBT")
         != std::string::npos;
}

void require(const bool value, const char* message)
{
  if (!value) {
    throw std::runtime_error(message);
  }
}

odb::dbMaster* makeMaster(odb::dbLib* lib, const char* name)
{
  auto master = odb::dbMaster::create(lib, name);
  master->setWidth(1000);
  master->setHeight(1000);
  master->setType(odb::dbMasterType::BLOCK);
  odb::dbMTerm::create(
      master, "BOT", odb::dbIoType::INPUT, odb::dbSigType::SIGNAL);
  odb::dbMTerm::create(
      master, "TOP", odb::dbIoType::OUTPUT, odb::dbSigType::SIGNAL);
  master->setFrozen();
  return master;
}

void run(odb::dbDatabase* db)
{
  auto tech = odb::dbTech::create(db, "test_tech");
  auto lib = odb::dbLib::create(db, "test_lib", tech);
  auto chip = odb::dbChip::create(db);
  auto block = odb::dbBlock::create(chip, "top");
  auto hbt_master = makeMaster(lib, "HBT_BOTIN");
  auto ordinary_master = makeMaster(lib, "ordinary_macro");
  auto protected_hbt = odb::dbInst::create(block, hbt_master, "HBT_A", true);
  auto unprotected_hbt = odb::dbInst::create(block, hbt_master, "HBT_B", true);
  auto ordinary = odb::dbInst::create(block, ordinary_master, "ordinary", true);
  auto original_net = odb::dbNet::create(block, "n_original");
  auto changed_net = odb::dbNet::create(block, "n_changed");
  protected_hbt->findITerm("BOT")->connect(original_net);
  protected_hbt->setLocation(4000, 6000);
  protected_hbt->setPlacementStatus(odb::dbPlacementStatus::FIRM);
  protected_hbt->setDoNotTouch(true);
  ordinary->setDoNotTouch(true);

  {
    dpl::lol::ScopedHbtEditAccess access(block, isHbt);
    require(!protected_hbt->isDoNotTouch(), "protected HBT was not opened");
    require(!unprotected_hbt->isDoNotTouch(),
            "unprotected HBT unexpectedly changed");
    require(ordinary->isDoNotTouch(), "ordinary protected instance was opened");

    // A counterfactual trial may reconnect/delete/replace a protected HBT,
    // then undo it.  DoNotTouch must remain cleared through that entire undo.
    odb::dbDatabase::beginEco(block);
    protected_hbt->findITerm("BOT")->disconnect();
    protected_hbt->findITerm("BOT")->connect(changed_net);
    odb::dbInst::destroy(protected_hbt);
    auto replacement = odb::dbInst::create(block, hbt_master, "HBT_A", true);
    replacement->findITerm("BOT")->connect(changed_net);
    odb::dbDatabase::endEco(block);
    odb::dbDatabase::undoEco(block);
    protected_hbt = block->findInst("HBT_A");
    require(protected_hbt != nullptr, "undo failed to restore HBT");
    require(protected_hbt->findITerm("BOT")->getNet() == original_net,
            "undo failed to restore HBT connectivity");
    require(!protected_hbt->isDoNotTouch(),
            "protection restored before final undo");

    odb::dbDatabase::beginEco(block);
    auto trial_hbt = odb::dbInst::create(block, hbt_master, "HBT_TRIAL", true);
    trial_hbt->findITerm("BOT")->connect(changed_net);
    odb::dbDatabase::endEco(block);
    odb::dbDatabase::undoEco(block);
    require(block->findInst("HBT_TRIAL") == nullptr,
            "new trial HBT could not be removed during undo");

    odb::dbDatabase::beginEco(block);
    auto new_hbt = odb::dbInst::create(block, hbt_master, "HBT_ACCEPTED", true);
    new_hbt->findITerm("BOT")->connect(changed_net);
    odb::dbDatabase::endEco(block);
    odb::dbDatabase::acceptEco(block);
    require(!new_hbt->isDoNotTouch(),
            "new HBT protected before transaction ended");
  }
  require(protected_hbt->isDoNotTouch(),
          "original protected HBT policy not restored");
  require(protected_hbt->getPlacementStatus() == odb::dbPlacementStatus::FIRM,
          "original fixed placement status not restored");
  require(protected_hbt->getLocation() == odb::Point(4000, 6000),
          "fixed HBT coordinates changed across transaction");
  require(!unprotected_hbt->isDoNotTouch(),
          "original unprotected policy not preserved");
  require(block->findInst("HBT_ACCEPTED")->isDoNotTouch(),
          "accepted new HBT not protected from later generic repair");
  require(ordinary->isDoNotTouch(),
          "ordinary instance protection not preserved");
  try {
    dpl::lol::ScopedHbtEditAccess access(block, isHbt);
    throw std::runtime_error("intentional scoped unwind");
  } catch (const std::runtime_error&) {
  }
  require(protected_hbt->isDoNotTouch(), "exception leaked an unprotected HBT");
  require(block->findInst("HBT_ACCEPTED")->isDoNotTouch(),
          "exception leaked an unprotected accepted HBT");
}

}  // namespace

int main()
{
  utl::Logger logger;
  auto db = odb::dbDatabase::create();
  db->setLogger(&logger);
  try {
    run(db);
    odb::dbDatabase::destroy(db);
    std::cout
        << "PASS: protected HBT reconnect/delete/recreate, ECO undo, "
           "new-HBT protection, ordinary protection, exception restoration\n";
  } catch (const std::exception& error) {
    std::cerr << "FAIL: " << error.what() << '\n';
    odb::dbDatabase::destroy(db);
    return 1;
  }
  return 0;
}
