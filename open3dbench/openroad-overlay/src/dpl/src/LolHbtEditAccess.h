// Scoped access to virtual HBTs owned by a topology transaction.  Ordinary
// repair/sizing still observes the original DoNotTouch protection.
#pragma once

#include <map>
#include <string>

#include "odb/db.h"

namespace dpl::lol {

class ScopedHbtEditAccess
{
 public:
  using IsHbt = bool (*)(const odb::dbInst*);

  ScopedHbtEditAccess(odb::dbBlock* block, const IsHbt is_hbt)
      : block_(block), is_hbt_(is_hbt)
  {
    if (block_ == nullptr) {
      return;
    }
    // Finish allocating the snapshot before changing any protection flag.
    // Name lookup, not dbInst pointers, survives delete/recreate and ECO undo.
    for (odb::dbInst* inst : block_->getInsts()) {
      if (is_hbt_(inst)) {
        original_.emplace(
            inst->getConstName(),
            SavedProtection{inst->isDoNotTouch(), inst->getPlacementStatus()});
      }
    }
    for (odb::dbInst* inst : block_->getInsts()) {
      if (original_.find(inst->getConstName()) != original_.end()) {
        inst->setDoNotTouch(false);
        // OpenDB's undo_deleteObject restores saved flags before calling
        // setLocation.  A saved FIRM/LOCKED flag therefore blocks recreation
        // at a nonzero origin.  Keep fixed HBT coordinates as obstacles, but
        // temporarily open their placement status across the entire journal.
        if (inst->getPlacementStatus().isFixed()) {
          inst->setPlacementStatus(odb::dbPlacementStatus::PLACED);
        }
      }
    }
  }

  ScopedHbtEditAccess(const ScopedHbtEditAccess&) = delete;
  ScopedHbtEditAccess& operator=(const ScopedHbtEditAccess&) = delete;

  ~ScopedHbtEditAccess()
  {
    if (block_ == nullptr) {
      return;
    }
    for (odb::dbInst* inst : block_->getInsts()) {
      if (is_hbt_(inst)) {
        const auto original = original_.find(inst->getConstName());
        // Preserve existing policy exactly; new accepted HBTs are protected
        // from subsequent generic 2D repair.  Restoration must happen AFTER
        // all ECO undos because DoNotTouch is not journaled and undo invokes
        // the same public disconnect/destroy methods that enforce the flag.
        if (original != original_.end()) {
          inst->setPlacementStatus(original->second.status);
        }
        inst->setDoNotTouch(
            original == original_.end() ? true : original->second.dont_touch);
      }
    }
  }

 private:
  struct SavedProtection
  {
    bool dont_touch;
    odb::dbPlacementStatus status;
  };
  odb::dbBlock* block_;
  IsHbt is_hbt_;
  std::map<std::string, SavedProtection, std::less<>> original_;
};

}  // namespace dpl::lol
